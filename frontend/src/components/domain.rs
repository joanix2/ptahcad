//! Mechanical / electronic sides of the Optimisation, Simulation and Usinage workbenches.
//!
//! Mechanical optimisation is topology optimisation and dimension solving;
//! electronic optimisation is component placement and routing on a board, which
//! is topology optimisation for PCBs. Simulation splits the same way, and Usinage: the
//! files of the machines, or a board made ready for its house.

use dioxus::prelude::*;

use crate::state::{AppState, Domain, Mode};

#[component]
pub fn DomainTabs(mode: Mode) -> Element {
    let state = use_context::<AppState>();
    let mut domain = match mode {
        Mode::Simulation => state.simulation_domain,
        Mode::Machining => state.machining_domain,
        _ => state.optimization_domain,
    };
    let current = domain();
    rsx! {
        nav { class: "domains",
            for d in Domain::ALL {
                button {
                    class: if current == d { "domain active" } else { "domain" },
                    onclick: move |_| domain.set(d),
                    "{d.label()}"
                }
            }
        }
    }
}
