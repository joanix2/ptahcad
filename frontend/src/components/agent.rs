//! Chat with the design agent (LangGraph + Claude). The agent proposes a whole
//! program; nothing changes in the editor until you apply it.

use dioxus::prelude::*;

use crate::api::{self, AgentReply, ChatMessage};
use crate::state::AppState;

#[derive(Clone, PartialEq)]
struct Turn {
    message: ChatMessage,
    reply: Option<AgentReply>,
}

#[component]
pub fn AgentPanel() -> Element {
    let state = use_context::<AppState>();
    let mut turns = use_signal(Vec::<Turn>::new);
    let mut draft = use_signal(String::new);
    let mut busy = use_signal(|| false);

    let mut send = move || {
        let text = draft.peek().trim().to_string();
        if text.is_empty() || *busy.peek() {
            return;
        }
        draft.set(String::new());
        turns.write().push(Turn {
            message: ChatMessage {
                role: "user".into(),
                content: text,
            },
            reply: None,
        });
        let history: Vec<ChatMessage> = turns.peek().iter().map(|t| t.message.clone()).collect();
        let source = state.source.peek().clone();
        busy.set(true);
        spawn(async move {
            match api::chat(&source, &history).await {
                Ok(reply) => turns.write().push(Turn {
                    message: ChatMessage {
                        role: "assistant".into(),
                        content: reply.reply.clone(),
                    },
                    reply: Some(reply),
                }),
                Err(e) => turns.write().push(Turn {
                    message: ChatMessage {
                        role: "assistant".into(),
                        content: format!("⚠ {e}"),
                    },
                    reply: None,
                }),
            }
            busy.set(false);
        });
    };

    rsx! {
        div { class: "agent",
            div { class: "chat",
                if turns.read().is_empty() {
                    div { class: "chat-empty",
                        p { "Décrivez ce que vous voulez fabriquer. L'agent écrit le programme, le vérifie avec le compilateur, puis vous le propose." }
                        p { class: "muted", "Exemples : « une boîte de 120 × 80 × 60 mm en contreplaqué 3 mm avec couvercle à charnière », « un support de servo SG90 imprimable »." }
                    }
                }
                for (i, t) in turns.read().iter().enumerate() {
                    div { key: "{i}", class: "msg {t.message.role}",
                        div { class: "content", "{t.message.content}" }
                        if let Some(r) = &t.reply {
                            if !r.steps.is_empty() {
                                div { class: "steps",
                                    for (k, s) in r.steps.iter().enumerate() {
                                        span { key: "{k}", class: "step", "{s.tool}" }
                                    }
                                }
                            }
                            if let Some(p) = &r.proposed {
                                div { class: "proposal",
                                    span { class: if p.ok { "badge ok" } else { "badge err" },
                                        if p.ok { "programme vérifié" } else { "le compilateur refuse ce programme" }
                                    }
                                    button {
                                        class: "primary",
                                        onclick: {
                                            let src = p.source.clone();
                                            move |_| {
                                                state.set_source(src.clone());
                                                state.select(crate::state::Selection::Nothing);
                                            }
                                        },
                                        "Appliquer au programme"
                                    }
                                }
                            }
                        }
                    }
                }
                if busy() { div { class: "msg assistant", div { class: "content muted", "L'agent réfléchit et teste…" } } }
            }
            div { class: "composer",
                textarea {
                    value: "{draft}",
                    placeholder: "Votre demande (Ctrl+Entrée pour envoyer)",
                    oninput: move |e| draft.set(e.value()),
                    onkeydown: move |e: KeyboardEvent| {
                        if e.key() == Key::Enter && e.modifiers().ctrl() { send() }
                    },
                }
                button { class: "primary", disabled: busy(), onclick: move |_| send(), "Envoyer" }
            }
        }
    }
}
