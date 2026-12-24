//! Modélisation: the model tree and its properties on the left; the central
//! view follows the selection (2D sketch editor, part or intermediate step in
//! 3D, assembly with joint sliders, laser sheets). The DSL view shows the code.

use dioxus::prelude::*;

use crate::components::{
    diagnostics::DiagnosticsPanel,
    editor::{Editor, FileList},
    generative::GenerativeView,
    library::{LibraryPanel, LibraryPreview},
    properties::Properties,
    sketcher::Sketcher,
    tree::ModelTree,
    viewer::{LaserView, Viewer3D},
};
use crate::state::{AppState, Selection};

#[component]
pub fn Modeling() -> Element {
    let mut state = use_context::<AppState>();
    let dsl = (state.dsl_view)();
    let library = (state.library_view)() && !dsl;
    let selection = (state.selection)();

    rsx! {
        div { class: "modeling",
            div { class: "side",
                div { class: "switch",
                    button { class: if !dsl && !library { "active" } else { "" },
                        onclick: move |_| { state.dsl_view.set(false); state.library_view.set(false); }, "Arbre" }
                    button { class: if library { "active" } else { "" },
                        onclick: move |_| { state.dsl_view.set(false); state.library_view.set(true); }, "Bibliothèque" }
                    button { class: if dsl { "active" } else { "" }, onclick: move |_| state.dsl_view.set(true), "DSL" }
                }
                if dsl {
                    FileList {}
                } else if library {
                    LibraryPanel {}
                } else {
                    ModelTree {}
                    Properties {}
                }
            }
            div { class: "center",
                div { class: "center-body",
                    if dsl {
                        Editor {}
                    } else {
                        match selection {
                            Selection::Sketch(name) => rsx! { Sketcher { name } },
                            Selection::Laser(name) => rsx! { LaserView { name } },
                            Selection::Generate(name) => rsx! { GenerativeView { name } },
                            Selection::Library(id) => rsx! { LibraryPreview { id } },
                            Selection::Assembly(name) => rsx! {
                                Viewer3D { assembly: name.clone(), caption: format!("Assemblage {name}") }
                            },
                            Selection::Part(name) => rsx! { Viewer3D { caption: format!("Pièce {name}") } },
                            Selection::Node { label, .. } => rsx! { Viewer3D { caption: format!("Étape : {label}") } },
                            _ => rsx! { Viewer3D { caption: "Toutes les pièces".to_string() } },
                        }
                    }
                }
                DiagnosticsPanel {}
            }
        }
    }
}
