//! PtahCAD Studio: a declarative CAD workbench in the browser.
//!
//! Left, the workbench (Scan, Modélisation, Optimisation, Simulation, Usinage); right, the
//! design agent. Every view is a projection of one program text.

mod api;
mod components;
mod state;

use components::{
    agent::AgentPanel, circuit::CircuitSimulation, domain::DomainTabs, header::Header,
    login::Login, machining::Machining, modeling::Modeling, optimization::Optimization,
    ordering::Ordering, placement::Placement, scan::ScanBench, simulation::Simulation,
};
use dioxus::prelude::*;
use state::{AppState, Domain, Mode};

const CSS: Asset = asset!("/assets/main.css");

fn main() {
    dioxus::launch(App);
}

/// The studio once the server lets this browser in: signed in, or no sign-in asked.
#[component]
fn App() -> Element {
    use_future(api::refresh_session);
    rsx! {
        document::Stylesheet { href: CSS }
        document::Title { "PtahCAD Studio" }
        match api::SESSION() {
            api::Session::Checking => rsx! { div { class: "login muted", "Connexion au serveur…" } },
            api::Session::SignedOut => rsx! { Login {} },
            api::Session::Unreachable(e) => rsx! {
                div { class: "login",
                    div { class: "login-card",
                        p { "Le serveur du studio ne répond pas." }
                        p { class: "muted", "{e}" }
                        button { onclick: move |_| { spawn(api::refresh_session()); }, "Réessayer" }
                    }
                }
            },
            api::Session::Open | api::Session::SignedIn(_) => rsx! { Studio {} },
        }
    }
}

#[component]
fn Studio() -> Element {
    let state = use_context_provider(AppState::new);
    state::use_sync(state);
    let agent_open = (state.agent_open)();

    rsx! {
        div { class: "app",
            Header {}
            div { class: if agent_open { "workspace with-agent" } else { "workspace" },
                main { class: "bench",
                    match (state.mode)() {
                        Mode::Scan => rsx! { ScanBench {} },
                        Mode::Modeling => rsx! { Modeling {} },
                        Mode::Optimization => rsx! {
                            DomainTabs { mode: Mode::Optimization }
                            if (state.optimization_domain)() == Domain::Mechanical {
                                Optimization {}
                            } else {
                                Placement {}
                            }
                        },
                        Mode::Simulation => rsx! {
                            DomainTabs { mode: Mode::Simulation }
                            if (state.simulation_domain)() == Domain::Mechanical {
                                Simulation {}
                            } else {
                                CircuitSimulation {}
                            }
                        },
                        Mode::Machining => rsx! {
                            DomainTabs { mode: Mode::Machining }
                            if (state.machining_domain)() == Domain::Mechanical {
                                Machining {}
                            } else {
                                Ordering {}
                            }
                        },
                    }
                }
                if agent_open {
                    aside { class: "agent-pane", AgentPanel {} }
                }
            }
        }
    }
}
