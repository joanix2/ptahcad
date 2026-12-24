//! Simulation > Électronique: a board that runs. A virtual one is its very program on a
//! simulated chip (ADR-035), so a robot can be tried before its board exists; the real one is
//! the one plugged into the computer of the server. Same page, same tool behind.

use std::collections::BTreeMap;

use dioxus::core::spawn_forever;
use dioxus::prelude::*;
use gloo_timers::future::TimeoutFuture;
use serde_json::{Value, json};

use crate::api;
use crate::state::AppState;

const G: f64 = 9.80665;
/// Between two questions to the board, ms.
const BEAT: u32 = 120;
/// How long a servo takes to go where the page asks, s: smooth, and quick enough to feel.
const GLIDE: f64 = 0.25;

fn f(v: &Value) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}

fn list(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

/// "SERVO_12" is read "Servo 12".
fn plain(name: &str) -> String {
    let words = name.replace('_', " ").to_lowercase();
    let mut letters = words.chars();
    match letters.next() {
        Some(first) => first.to_uppercase().chain(letters).collect(),
        None => String::new(),
    }
}

/// A figure as it is said: "4.5", "6", never "6.00".
fn short(value: f64) -> String {
    let text = format!("{value:.2}");
    text.trim_end_matches('0')
        .trim_end_matches('.')
        .replace('.', ",")
}

/// Why the board has stopped: the measure that has left its limits, or the name of the fault.
fn cause(about: &Value, now: &Value, name: &str) -> String {
    let limit = &about["limits"][name];
    let Some(measure) = limit["measure"].as_str() else {
        return plain(name);
    };
    let unit = list(&about["measures"])
        .iter()
        .find(|m| m["name"] == measure)
        .map(|m| text(&m["unit"]).to_string())
        .unwrap_or_default();
    let (value, least, most) = (
        f(&now["measures"][measure]),
        f(&limit["lowest"]),
        f(&limit["highest"]),
    );
    let allowed = if least <= 0.0 {
        format!("{} {unit} au plus", short(most))
    } else {
        format!("de {} à {} {unit}", short(least), short(most))
    };
    let here = if (least..=most).contains(&value) {
        "revenu à"
    } else {
        "à"
    };
    format!(
        "« {} » {here} {} {unit}, permis {allowed}",
        plain(measure),
        short(value)
    )
}

/// How far the board feels that it leans, forward then left, in degrees.
fn lean(motion: &Value) -> Option<(f64, f64)> {
    if motion["ready"] != true {
        return None;
    }
    let down = list(&motion["down"]);
    let (x, y, z) = (f(down.first()?), f(down.get(1)?), f(down.get(2)?));
    Some((
        x.atan2(y.hypot(z)).to_degrees(),
        y.atan2(x.hypot(z)).to_degrees(),
    ))
}

/// What to tell the motion sensor of a virtual board that leans, at rest.
fn leaning(forward: f64, left: f64) -> Value {
    let (x, y) = (
        -forward.to_radians().sin(),
        -left.to_radians().sin() * forward.to_radians().cos(),
    );
    let z = (1.0 - x * x - y * y).max(0.0).sqrt();
    json!({ "feel": [[0, 0, 0], [G * x, G * y, G * z]] })
}

#[derive(Clone, Copy, PartialEq)]
struct Talk {
    id: Signal<Option<String>>,
    about: Signal<Value>,
    now: Signal<Value>,
    /// Angles asked on the page, not said to the board yet.
    goals: Signal<BTreeMap<String, f64>>,
    /// The other things to do, in order.
    todo: Signal<Vec<Value>>,
    /// Why the board refused, or that it left.
    trouble: Signal<Option<String>>,
}

impl Talk {
    fn ask(mut self, what: Value) {
        self.todo.write().push(what);
    }

    fn aim(mut self, servo: &str, angle: f64) {
        self.goals.write().insert(servo.to_string(), angle);
    }

    fn open(mut self, source: String, port: Option<String>, mut busy: Signal<bool>) {
        busy.set(true);
        spawn(async move {
            self.trouble.set(None);
            match api::talk_start(&source, port.as_deref()).await {
                Ok(r) => {
                    self.goals.write().clear();
                    self.todo.write().clear();
                    self.about.set(r["about"].clone());
                    self.now.set(r["now"].clone());
                    self.id.set(r["id"].as_str().map(str::to_string));
                }
                Err(e) => self.trouble.set(Some(e)),
            }
            busy.set(false);
        });
    }

    fn close(mut self) {
        if let Some(id) = self.id.write().take() {
            spawn_forever(async move {
                let _ = api::talk_stop(&id).await;
            });
        }
    }

    /// Says to the board what the page asks, or asks how it is.
    async fn beat(mut self, id: &str) {
        let goals = std::mem::take(&mut *self.goals.write());
        if !goals.is_empty() {
            self.todo
                .write()
                .push(json!({ "aim": goals, "seconds": GLIDE }));
        }
        let todo = std::mem::take(&mut *self.todo.write());
        if todo.is_empty() {
            match api::talk_now(id).await {
                Ok(now) => self.now.set(now),
                Err(e) => {
                    self.trouble.set(Some(e));
                    self.id.set(None);
                }
            }
        }
        for what in todo {
            match api::talk_act(id, what).await {
                Ok(now) => {
                    self.now.set(now);
                    self.trouble.set(None);
                }
                Err(e) => self.trouble.set(Some(e)),
            }
        }
    }
}

#[component]
pub fn Talking() -> Element {
    let state = use_context::<AppState>();
    let busy = use_signal(|| false);
    let ports = use_resource(api::talk_ports);
    let talk = Talk {
        id: use_signal(|| None),
        about: use_signal(|| Value::Null),
        now: use_signal(|| Value::Null),
        goals: use_signal(BTreeMap::new),
        todo: use_signal(Vec::new),
        trouble: use_signal(|| None),
    };
    use_future(move || async move {
        loop {
            let id = talk.id.peek().clone();
            if let Some(id) = id {
                talk.beat(&id).await;
            }
            TimeoutFuture::new(BEAT).await;
        }
    });
    use_drop(move || talk.close());

    let plugged = match ports.read().as_ref() {
        Some(Ok(p)) => list(&p["ports"]),
        _ => vec![],
    };
    let open = talk.id.read().is_some();
    rsx! {
        section { class: "circuit-board talking",
            header {
                h4 { "Parler à la carte" }
                span { class: "muted",
                    "Une carte virtuelle fait tourner le vrai programme sur une puce simulée : on l'essaie avant de l'avoir."
                }
            }
            div { class: "machining-actions",
                if open {
                    button { onclick: move |_| talk.close(), "Éteindre" }
                } else {
                    button { class: "primary", disabled: busy(),
                        onclick: move |_| talk.open(state.source.peek().clone(), None, busy),
                        if busy() { "Démarrage…" } else { "Allumer une carte virtuelle" }
                    }
                    for p in plugged {
                        button { key: "{p}", disabled: busy(),
                            onclick: move |_| talk.open(String::new(), p.as_str().map(str::to_string), busy),
                            "Parler à la carte branchée ({text(&p)})"
                        }
                    }
                }
            }
            if let Some(why) = talk.trouble.read().as_ref() {
                p { class: "finding warning", "{why}" }
            }
            if open {
                Panel { talk }
            }
        }
    }
}

#[component]
fn Panel(talk: Talk) -> Element {
    let about = talk.about.read().clone();
    let now = talk.now.read().clone();
    let simulated = about["virtual"] == true;
    let wrong = list(&now["wrong"]);
    let still = list(&now["now_wrong"]);
    let servos = list(&about["servos"]);
    rsx! {
        p { class: if wrong.is_empty() { "verdict ok" } else { "verdict no" },
            "{text(&about[\"name\"])}, allumée depuis {f(&now[\"seconds\"]):.0} s. "
            if wrong.is_empty() {
                "Tout va bien."
            } else {
                "Elle a libéré les servos : "
                b { "{wrong.iter().map(|w| cause(&about, &now, text(w))).collect::<Vec<_>>().join(\" ; \")}" }
                "."
            }
        }
        if !wrong.is_empty() {
            div { class: "machining-actions",
                button { class: "primary", disabled: !still.is_empty(), onclick: move |_| talk.ask(json!({ "clear": true })), "C'est réparé, reprendre" }
                if !still.is_empty() {
                    span { class: "muted", "Le problème est toujours là." }
                }
            }
        }
        div { class: "talking-body",
            div { class: "talking-servos",
                for group in list(&about["groups"]) {
                    div { key: "{group}", class: "talking-group",
                        h5 { "Servos « {text(&group)} » : {mode(text(&now[\"groups\"][text(&group)]))}" }
                        for s in servos.iter().filter(|s| s["group"] == group) {
                            ServoRow { key: "{s[\"name\"]}", talk, servo: s.clone(), simulated }
                        }
                    }
                }
                div { class: "machining-actions",
                    button { onclick: move |_| talk.ask(json!({ "release": true })), "Libérer les servos" }
                }
            }
            div { class: "talking-measures",
                h5 { "Mesures" }
                for m in list(&about["measures"]) {
                    Measure { key: "{m[\"name\"]}", talk, name: text(&m["name"]).to_string(), unit: text(&m["unit"]).to_string(), simulated }
                }
                h5 { "Capteurs" }
                div { class: "picks",
                    for i in list(&about["inputs"]) {
                        {
                            let name = text(&i).to_string();
                            let on = now["inputs"][&name] == true;
                            rsx! {
                                button { key: "{name}", class: if on { "mini active" } else { "mini" }, disabled: !simulated,
                                    title: if simulated { "Changer ce que le capteur dit" } else { "Ce que le capteur dit" },
                                    onclick: move |_| talk.ask(json!({ "touch": name.clone(), "value": if on { 0 } else { 1 } })),
                                    "{plain(text(&i))}"
                                }
                            }
                        }
                    }
                }
                for p in list(&about["plugs"]) {
                    Modules { key: "{p}", talk, plug: text(&p).to_string(), simulated }
                }
                if about["moves"] == true {
                    Balance { talk, simulated }
                }
            }
        }
    }
}

fn mode(word: &str) -> &'static str {
    match word {
        "active" => "ils bougent",
        "holding" => "ils tiennent leur place",
        "open" => "à la main",
        "fault" => "arrêtés par une panne",
        _ => "libres",
    }
}

#[component]
fn ServoRow(talk: Talk, servo: Value, simulated: bool) -> Element {
    let mut asked = use_signal(|| None::<f64>);
    let name = text(&servo["name"]).to_string();
    let now = talk.now.read();
    let told = &now["servos"][&name];
    let on = told["on"] == true;
    let at = asked().unwrap_or(f(&told["angle"]));
    let pulse = f(&now["pins"]["servo"][&name]);
    let who = name.clone();
    rsx! {
        label { class: if on { "talking-servo on" } else { "talking-servo" },
            span { class: "mono", "{plain(&name)}" }
            input { r#type: "range", min: "{f(&servo[\"lowest\"])}", max: "{f(&servo[\"highest\"])}", step: "1", value: "{at:.0}",
                oninput: move |e| {
                    if let Ok(angle) = e.value().parse::<f64>() {
                        asked.set(Some(angle));
                        talk.aim(&who, angle);
                    }
                },
            }
            span { class: "num", if on { "{f(&told[\"angle\"]):.0}°" } else { "libre" } }
            if simulated {
                span { class: "num muted", if pulse > 0.0 { "{pulse:.0} µs" } }
            }
        }
    }
}

#[component]
fn Measure(talk: Talk, name: String, unit: String, simulated: bool) -> Element {
    let value = f(&talk.now.read()["measures"][&name]);
    let who = name.clone();
    rsx! {
        div { class: "talking-measure",
            span { class: "mono", "{plain(&name)}" }
            span { class: "num", "{value:.2} {unit}" }
            if simulated {
                input { r#type: "number", step: "0.1", placeholder: "changer",
                    title: "La valeur que la carte virtuelle doit mesurer",
                    onchange: move |e| {
                        if let Ok(v) = e.value().replace(',', ".").parse::<f64>() {
                            talk.ask(json!({ "touch": who.clone(), "value": v }));
                        }
                    },
                }
            }
        }
    }
}

/// The devices on two wires (I2C) that are plugged in: which ones answer, and what they often
/// are. A virtual board starts with none, so the page offers some.
#[component]
fn Modules(talk: Talk, plug: String, simulated: bool) -> Element {
    let found = talk.now.read()["found"].get(&plug).map(list);
    let offered = list(&talk.about.read()["modules"]);
    let (seek, attach) = (plug.clone(), plug.clone());
    rsx! {
        h5 { "Prise {plug}" }
        p { class: "muted", "Un écran, un capteur de distance ou un autre module I2C se branche là." }
        if let Some(found) = found {
            if found.is_empty() {
                p { "Rien ne répond." }
            }
            for m in found {
                p { key: "{m[\"address\"]}",
                    span { class: "mono", "0x{m[\"address\"].as_u64().unwrap_or(0):02x}" }
                    if text(&m["often"]).is_empty() {
                        " répond."
                    } else {
                        " répond : souvent {text(&m[\"often\"])}."
                    }
                }
            }
        }
        div { class: "machining-actions",
            button { onclick: move |_| talk.ask(json!({ "seek": seek.clone() })), "Chercher ce qui est branché" }
            if simulated {
                select { value: "",
                    onchange: move |e| {
                        if let Ok(address) = e.value().parse::<u8>() {
                            talk.ask(json!({ "attach": attach.clone(), "address": address }));
                        }
                    },
                    option { value: "", "Brancher un module virtuel…" }
                    for m in offered {
                        option { key: "{m[\"address\"]}", value: "{m[\"address\"]}", "{text(&m[\"often\"])}" }
                    }
                }
            }
        }
    }
}

/// How the board leans: as it feels it and, on a virtual one, as it is told.
#[component]
fn Balance(talk: Talk, simulated: bool) -> Element {
    let mut forward = use_signal(|| 0.0);
    let mut left = use_signal(|| 0.0);
    let felt = lean(&talk.now.read()["motion"]);
    rsx! {
        h5 { "Équilibre" }
        p { class: "muted",
            if let Some((x, y)) = felt {
                "La carte se sent penchée de {x:.0}° vers l'avant et de {y:.0}° vers la gauche."
            } else {
                "Le capteur de mouvement démarre."
            }
        }
        if simulated {
            for (label, mut angle) in [("Vers l'avant", forward), ("Vers la gauche", left)] {
                label { key: "{label}", class: "talking-servo on",
                    span { "{label}" }
                    input { r#type: "range", min: "-60", max: "60", step: "1", value: "{angle:.0}",
                        oninput: move |e| {
                            angle.set(e.value().parse().unwrap_or(0.0));
                            talk.ask(leaning(forward(), left()));
                        },
                    }
                    span { class: "num", "{angle:.0}°" }
                }
            }
            button { class: "link", onclick: move |_| { forward.set(0.0); left.set(0.0); talk.ask(leaning(0.0, 0.0)); }, "La remettre droite" }
        }
    }
}
