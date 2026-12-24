//! Property panel: the selected declaration as editable fields.
//!
//! Each field edits the exact span of text it came from; the server re-parses
//! and sends back the new text and blocks, so nothing is stored here.

use dioxus::prelude::*;

use crate::api::{self, Arg, Block, Expr, Span};
use crate::state::{AppState, Selection};

fn apply(mut state: AppState, result: Result<api::Edited, String>) {
    match result {
        Ok(edited) => {
            state.set_source(edited.source);
            state.blocks.set(edited.blocks);
            state.status(None);
        }
        Err(e) => state.status(Some(e)),
    }
}

pub fn edit(state: AppState, span: Span, text: String) {
    let source = state.source.peek().clone();
    spawn(async move { apply(state, api::edit_span(&source, &span, &text).await) });
}

pub fn delete(state: AppState, span: Span) {
    let source = state.source.peek().clone();
    spawn(async move {
        apply(state, api::delete_span(&source, &span).await);
        state.select(Selection::Nothing);
    });
}

pub fn insert(state: AppState, snippet: String, container_end: Option<usize>) {
    let source = state.source.peek().clone();
    spawn(async move { apply(state, api::insert(&source, &snippet, container_end).await) });
}

/// The block whose span starts at `start`, at any depth.
pub fn find_block(blocks: &[Block], start: usize) -> Option<Block> {
    for b in blocks {
        if b.span.start == start {
            return Some(b.clone());
        }
        if let Some(found) = find_block(&b.children, start) {
            return Some(found);
        }
    }
    None
}

pub fn find_named(blocks: &[Block], kinds: &[&str], name: &str) -> Option<Block> {
    blocks
        .iter()
        .find(|b| kinds.contains(&b.kind.as_str()) && b.name.as_deref() == Some(name))
        .cloned()
}

#[component]
pub fn Properties() -> Element {
    let state = use_context::<AppState>();
    let blocks = state.blocks.read().blocks.clone();
    let selected = match (state.selection)() {
        Selection::Nothing => None,
        Selection::Decl(span) => find_block(&blocks, span.start),
        Selection::Sketch(n) => find_named(&blocks, &["sketch"], &n),
        Selection::Part(n) | Selection::Node { part: n, .. } => {
            find_named(&blocks, &["part", "component"], &n)
        }
        Selection::Assembly(n) => find_named(&blocks, &["assembly"], &n),
        Selection::Laser(n) => find_named(&blocks, &["laser_cut"], &n),
        Selection::Generate(n) => find_named(&blocks, &["generate"], &n),
        Selection::Library(_) => None,
    };
    rsx! {
        div { class: "properties",
            h4 { "Propriétés" }
            match selected {
                Some(block) => rsx! { BlockCard { block } },
                None => rsx! { p { class: "muted", "Sélectionnez un élément de l'arbre." } },
            }
        }
    }
}

#[component]
pub fn BlockCard(block: Block) -> Element {
    let state = use_context::<AppState>();
    let span = block.span.clone();
    let class = if block.children.is_empty() {
        format!("block leaf kind-{}", block.kind)
    } else {
        format!("block kind-{}", block.kind)
    };
    rsx! {
        div { class: "{class}",
            div { class: "block-head",
                span { class: "block-kind", "{block.label}" }
                if let Some(n) = &block.name { span { class: "block-name", "{n}" } }
                div { class: "spacer" }
                button { class: "mini danger", title: "Supprimer", onclick: move |_| delete(state, span.clone()), "✕" }
            }
            if let Some(s) = &block.slider {
                SliderField { block: block.clone(), slider: s.clone() }
            }
            for (i, f) in block.fields.iter().enumerate() {
                div { key: "{i}", class: "field",
                    span { class: "field-label", "{f.label}" }
                    match (&f.expr, &f.span) {
                        (Some(e), _) => rsx! { ExprView { expr: e.clone() } },
                        (None, Some(s)) => rsx! { TextInput { text: f.text.clone(), span: s.clone() } },
                        (None, None) => rsx! { span { class: "readonly", "{f.text}" } },
                    }
                }
            }
            if !block.children.is_empty() {
                div { class: "children",
                    for (i, child) in block.children.iter().enumerate() {
                        BlockCard { key: "{i}-{child.span.start}", block: child.clone() }
                    }
                }
            }
        }
    }
}

#[component]
fn SliderField(block: Block, slider: api::Slider) -> Element {
    let state = use_context::<AppState>();
    let span = block
        .fields
        .iter()
        .find(|f| f.key == "value")
        .and_then(|f| f.span.clone());
    let mut shown = use_signal(|| slider.value);
    let step = ((slider.max - slider.min) / 200.0).max(0.001);
    rsx! {
        div { class: "slider",
            input {
                r#type: "range",
                min: "{slider.min}",
                max: "{slider.max}",
                step: "{step}",
                value: "{shown}",
                oninput: move |e: FormEvent| {
                    if let Ok(v) = e.value().parse::<f64>() {
                        shown.set(v)
                    }
                },
                onchange: move |e: FormEvent| {
                    if let (Some(span), Ok(v)) = (span.clone(), e.value().parse::<f64>()) {
                        let rounded = (v * 1000.0).round() / 1000.0;
                        edit(state, span, format!("{rounded}{}", slider.unit));
                    }
                },
            }
            span { class: "value", "{shown:.2} {slider.unit}" }
        }
    }
}

#[component]
pub fn ExprView(expr: Expr) -> Element {
    match expr {
        Expr::Call { function, args, .. } => rsx! {
            div { class: "call",
                span { class: "fn", "{function}" }
                div { class: "args",
                    for (i, a) in args.into_iter().enumerate() {
                        ArgView { key: "{i}", arg: a }
                    }
                }
            }
        },
        Expr::Tuple { items, .. } => rsx! {
            span { class: "tuple",
                "("
                for (i, item) in items.into_iter().enumerate() {
                    span { key: "{i}",
                        if i > 0 { ", " }
                        ExprView { expr: item }
                    }
                }
                ")"
            }
        },
        Expr::Text { text, span } => rsx! { TextInput { text, span } },
    }
}

#[component]
fn ArgView(arg: Arg) -> Element {
    rsx! {
        div { class: "arg",
            if let Some(n) = &arg.name { span { class: "arg-name", "{n} =" } }
            ExprView { expr: arg.value.clone() }
        }
    }
}

#[component]
fn TextInput(text: String, span: Span) -> Element {
    let state = use_context::<AppState>();
    let width = text.chars().count().clamp(2, 60) + 1;
    rsx! {
        input {
            class: "expr-input",
            style: "width: calc({width}ch + 14px)",
            value: "{text}",
            onchange: move |e: FormEvent| {
                let v = e.value();
                if v != text {
                    edit(state, span.clone(), v)
                }
            },
        }
    }
}
