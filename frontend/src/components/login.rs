//! Sign-in screen. There is no sign-up: an administrator adds each account on the
//! server (`ptahcad-studio-users add <name>`).

use dioxus::prelude::*;

use crate::api;

#[component]
pub fn Login() -> Element {
    let mut name = use_signal(String::new);
    let mut password = use_signal(String::new);
    let mut error = use_signal(|| None::<String>);
    let mut busy = use_signal(|| false);

    let submit = move |e: FormEvent| {
        e.prevent_default();
        if busy() {
            return;
        }
        busy.set(true);
        error.set(None);
        let (n, p) = (name.peek().trim().to_owned(), password.peek().clone());
        spawn(async move {
            if let Err(e) = api::login(n, p).await {
                error.set(Some(e));
                password.set(String::new());
            }
            busy.set(false);
        });
    };

    rsx! {
        div { class: "login",
            form { class: "login-card", onsubmit: submit,
                div { class: "brand", span { class: "logo", "◆" } " PtahCAD Studio" }
                label { "Nom"
                    input {
                        r#type: "text",
                        autocomplete: "username",
                        autofocus: true,
                        value: "{name}",
                        oninput: move |e| name.set(e.value()),
                    }
                }
                label { "Mot de passe"
                    input {
                        r#type: "password",
                        autocomplete: "current-password",
                        value: "{password}",
                        oninput: move |e| password.set(e.value()),
                    }
                }
                if let Some(e) = error() {
                    p { class: "login-error", "{e}" }
                }
                button {
                    class: "primary",
                    r#type: "submit",
                    disabled: busy() || name().trim().is_empty() || password().is_empty(),
                    if busy() { "Connexion…" } else { "Se connecter" }
                }
                p { class: "muted", "Pas de compte ? Demandez-le à l'administrateur du studio." }
            }
        }
    }
}
