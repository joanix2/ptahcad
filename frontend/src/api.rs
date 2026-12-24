//! Typed client of the FastAPI backend. Every call sends the program text:
//! the server is stateless and the editor's text is the source of truth.

use dioxus::prelude::*;
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};

fn base() -> String {
    web_sys::window()
        .and_then(|w| w.location().origin().ok())
        .unwrap_or_else(|| "http://127.0.0.1:8000".into())
}

// ---- session --------------------------------------------------------------

/// Where the browser keeps the sign-in token; the JavaScript downloads read it too.
const TOKEN_KEY: &str = "ptahcad-token";

/// The sign-in state of the studio, as `/api/auth/me` tells it.
#[derive(Clone, Debug, PartialEq)]
pub enum Session {
    Checking,
    /// The server asks for no sign-in (a studio on this computer).
    Open,
    SignedIn(User),
    SignedOut,
    /// The server did not answer: the message, and a button to ask again.
    Unreachable(String),
}

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct User {
    pub name: String,
    pub role: String,
}

/// Any call answered 401 lands here, so the studio goes back to the sign-in screen.
pub static SESSION: GlobalSignal<Session> = Signal::global(|| Session::Checking);

fn storage() -> Option<web_sys::Storage> {
    web_sys::window().and_then(|w| w.local_storage().ok().flatten())
}

pub fn token() -> Option<String> {
    storage().and_then(|s| s.get_item(TOKEN_KEY).ok().flatten())
}

fn set_token(token: &str) {
    if let Some(s) = storage() {
        let _ = s.set_item(TOKEN_KEY, token);
    }
}

pub fn sign_out() {
    if let Some(s) = storage() {
        let _ = s.remove_item(TOKEN_KEY);
    }
    *SESSION.write() = Session::SignedOut;
}

fn authorized(request: reqwest::RequestBuilder) -> reqwest::RequestBuilder {
    // A token is ASCII; anything else in storage is not one of ours.
    match token().filter(|t| t.is_ascii()) {
        Some(t) => request.bearer_auth(t),
        None => request,
    }
}

async fn answer<T: DeserializeOwned>(response: reqwest::Response) -> Result<T, String> {
    let status = response.status();
    if !status.is_success() {
        let text = response.text().await.unwrap_or_default();
        let detail = serde_json::from_str::<Value>(&text)
            .ok()
            .and_then(|v| v.get("detail").map(|d| d.to_string()))
            .unwrap_or(text);
        if status == reqwest::StatusCode::UNAUTHORIZED {
            sign_out();
        }
        return Err(format!("{status} : {detail}"));
    }
    response
        .json::<T>()
        .await
        .map_err(|e| format!("réponse illisible : {e}"))
}

async fn post<T: DeserializeOwned>(path: &str, body: Value) -> Result<T, String> {
    let request = reqwest::Client::new()
        .post(format!("{}{}", base(), path))
        .json(&body);
    let response = authorized(request)
        .send()
        .await
        .map_err(|e| format!("réseau : {e}"))?;
    answer(response).await
}

async fn get<T: DeserializeOwned>(path: &str) -> Result<T, String> {
    let request = reqwest::Client::new().get(format!("{}{}", base(), path));
    let response = authorized(request)
        .send()
        .await
        .map_err(|e| format!("réseau : {e}"))?;
    answer(response).await
}

#[derive(Deserialize)]
struct Me {
    auth: bool,
    user: Option<User>,
}

/// Ask the server who is signed in, and set [`SESSION`].
pub async fn refresh_session() {
    let session = match get::<Me>("/api/auth/me").await {
        Ok(Me { auth: false, .. }) => Session::Open,
        Ok(Me {
            user: Some(user), ..
        }) => Session::SignedIn(user),
        Ok(Me { user: None, .. }) => Session::SignedOut,
        Err(e) if e.starts_with("401") => Session::SignedOut,
        Err(e) => Session::Unreachable(e),
    };
    *SESSION.write() = session;
}

#[derive(Deserialize)]
struct LoginAnswer {
    token: String,
    user: User,
}

pub async fn login(name: String, password: String) -> Result<(), String> {
    let response = reqwest::Client::new()
        .post(format!("{}/api/auth/login", base()))
        .json(&json!({"name": name, "password": password}))
        .send()
        .await
        .map_err(|e| format!("réseau : {e}"))?;
    let status = response.status();
    if !status.is_success() {
        let text = response.text().await.unwrap_or_default();
        return Err(serde_json::from_str::<Value>(&text)
            .ok()
            .and_then(|v| v.get("detail").and_then(Value::as_str).map(str::to_owned))
            .unwrap_or(text));
    }
    let answer: LoginAnswer = response
        .json()
        .await
        .map_err(|e| format!("réponse illisible : {e}"))?;
    set_token(&answer.token);
    *SESSION.write() = Session::SignedIn(answer.user);
    Ok(())
}

// ---- diagnostics ------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize, Default)]
pub struct Span {
    pub start: usize,
    pub end: usize,
    pub line: usize,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct DiagSpan {
    pub line: usize,
    pub column: usize,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Diagnostic {
    pub code: String,
    pub severity: String,
    pub message: String,
    pub span: Option<DiagSpan>,
    pub hint: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize, Default)]
pub struct Summary {
    pub parts: Vec<String>,
    pub sketches: Vec<String>,
    pub assemblies: Vec<String>,
    #[serde(default)]
    pub laser_cuts: Vec<String>,
    #[serde(default)]
    pub generates: Vec<String>,
    #[serde(default)]
    pub boards: Vec<String>,
    pub unknowns: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize, Default)]
pub struct CheckReport {
    pub ok: bool,
    pub diagnostics: Vec<Diagnostic>,
    pub summary: Option<Summary>,
}

// ---- blocks -----------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Expr {
    Call {
        function: String,
        span: Span,
        args: Vec<Arg>,
    },
    Tuple {
        span: Span,
        items: Vec<Expr>,
    },
    Text {
        text: String,
        span: Span,
    },
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Arg {
    pub name: Option<String>,
    pub value: Expr,
    pub span: Span,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Field {
    pub key: String,
    pub label: String,
    pub text: String,
    pub span: Option<Span>,
    pub expr: Option<Expr>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Slider {
    pub value: f64,
    pub min: f64,
    pub max: f64,
    pub unit: String,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Block {
    pub kind: String,
    pub label: String,
    pub name: Option<String>,
    pub span: Span,
    pub fields: Vec<Field>,
    pub children: Vec<Block>,
    #[serde(default)]
    pub slider: Option<Slider>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize, Default)]
pub struct Blocks {
    pub ok: bool,
    pub module: Option<String>,
    pub blocks: Vec<Block>,
    pub diagnostics: Vec<Diagnostic>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Template {
    pub context: String,
    pub kind: String,
    pub label: String,
    pub snippet: String,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Edited {
    pub source: String,
    pub blocks: Blocks,
}

// ---- sketches ---------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct SketchPoint {
    pub name: String,
    pub x: f64,
    pub y: f64,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct SketchEdge {
    pub name: String,
    pub kind: String,
    pub points: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct SketchConstraint {
    pub text: String,
    pub label: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize, Default)]
pub struct SketchModel {
    pub name: String,
    #[serde(default)]
    pub lets: Vec<String>,
    pub points: Vec<SketchPoint>,
    pub edges: Vec<SketchEdge>,
    pub constraints: Vec<SketchConstraint>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct SketchSolved {
    #[serde(default)]
    pub source: Option<String>,
    pub model: SketchModel,
    pub ok: bool,
    pub dof: Option<i64>,
    pub closed: bool,
    pub diagnostics: Vec<Diagnostic>,
}

// ---- agent ------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Step {
    pub tool: String,
    pub args: Value,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Proposed {
    pub source: String,
    pub ok: bool,
    pub diagnostics: Vec<Diagnostic>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct AgentReply {
    pub reply: String,
    pub steps: Vec<Step>,
    pub proposed: Option<Proposed>,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Example {
    pub name: String,
    pub source: String,
}

// ---- calls ------------------------------------------------------------------

pub async fn examples() -> Result<Vec<Example>, String> {
    get("/api/examples").await
}

/// The box generator's parametres.json (already parsed), as a .ptah program.
pub async fn import_box(params: Value, name: &str) -> Result<String, String> {
    let reply: Value = post(
        "/api/laser/import-box",
        json!({ "params": params, "name": name }),
    )
    .await?;
    reply["source"]
        .as_str()
        .map(str::to_string)
        .ok_or_else(|| "réponse sans programme".to_string())
}

pub async fn templates() -> Result<Vec<Template>, String> {
    get("/api/blocks/templates").await
}

pub async fn check(source: &str) -> Result<CheckReport, String> {
    post("/api/check", json!({ "source": source })).await
}

/// The scene stays raw JSON: it goes straight to the three.js viewer.
pub async fn scene(source: &str, part: Option<&str>) -> Result<Value, String> {
    post("/api/scene", json!({ "source": source, "part": part })).await
}

/// One node of a part's geometry tree, built on its own.
pub async fn preview(source: &str, part: &str, span: &Span) -> Result<Value, String> {
    post(
        "/api/preview",
        json!({ "source": source, "part": part, "start": span.start, "end": span.end }),
    )
    .await
}

pub async fn solve(source: &str) -> Result<Value, String> {
    post("/api/solve", json!({ "source": source })).await
}

pub async fn simulate(source: &str, assembly: Option<&str>) -> Result<Value, String> {
    post(
        "/api/simulate",
        json!({ "source": source, "assembly": assembly }),
    )
    .await
}

/// The manufacturing files of each machine (Usinage tab): builds the program once.
pub async fn fabrication(source: &str) -> Result<Value, String> {
    post("/api/fabrication", json!({ "source": source })).await
}

pub async fn circuit(source: &str) -> Result<Value, String> {
    post("/api/circuit", json!({ "source": source })).await
}

/// Place the components. `heat`: 1 forgets the present positions, 0.1 improves them;
/// `effort`: times the usual search, 0 moves nothing and tells how good the board is.
pub async fn place(
    source: &str,
    clearance_mm: f64,
    heat: f64,
    effort: f64,
) -> Result<Value, String> {
    post(
        "/api/place",
        json!({ "source": source, "clearance_mm": clearance_mm, "heat": heat, "effort": effort }),
    )
    .await
}

pub async fn pose(source: &str, pose: &[(String, String)]) -> Result<Value, String> {
    let pose: serde_json::Map<String, Value> = pose
        .iter()
        .map(|(k, v)| (k.clone(), Value::String(v.clone())))
        .collect();
    post("/api/pose", json!({ "source": source, "pose": pose })).await
}

pub async fn blocks(source: &str) -> Result<Blocks, String> {
    post("/api/blocks", json!({ "source": source })).await
}

pub async fn edit_span(source: &str, span: &Span, text: &str) -> Result<Edited, String> {
    post(
        "/api/blocks/edit",
        json!({ "source": source, "start": span.start, "end": span.end, "text": text }),
    )
    .await
}

pub async fn delete_span(source: &str, span: &Span) -> Result<Edited, String> {
    post(
        "/api/blocks/delete",
        json!({ "source": source, "start": span.start, "end": span.end }),
    )
    .await
}

pub async fn insert(
    source: &str,
    snippet: &str,
    container_end: Option<usize>,
) -> Result<Edited, String> {
    post(
        "/api/blocks/insert",
        json!({ "source": source, "snippet": snippet, "container_end": container_end }),
    )
    .await
}

pub async fn sketch_extract(source: &str, name: &str) -> Result<SketchSolved, String> {
    post(
        "/api/sketch/extract",
        json!({ "source": source, "name": name }),
    )
    .await
}

pub async fn sketch_apply(source: &str, model: &SketchModel) -> Result<SketchSolved, String> {
    post(
        "/api/sketch/apply",
        json!({ "source": source, "model": model }),
    )
    .await
}

pub async fn chat(source: &str, messages: &[ChatMessage]) -> Result<AgentReply, String> {
    post(
        "/api/agent/chat",
        json!({ "source": source, "messages": messages }),
    )
    .await
}

// ---- generative design ------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct GenerateStep {
    pub iteration: u32,
    pub compliance_nmm: f64,
    pub volume_fraction: f64,
    pub seconds: f64,
}

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct GenerateResult {
    pub stats: Value,
    pub converged: bool,
}

/// One run as the server sees it. Meshes stay as raw JSON: they go straight
/// to the 3D view.
#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct GenerateJob {
    pub id: String,
    pub name: String,
    pub state: String,
    pub history: Vec<GenerateStep>,
    pub preview_iteration: u32,
    pub diagnostics: Vec<Value>,
    pub elapsed: f64,
    pub result: Option<GenerateResult>,
    #[serde(skip)]
    pub raw: Value,
}

#[derive(Deserialize)]
struct Started {
    job: String,
}

pub async fn generate_start(source: &str, name: &str, verify: bool) -> Result<String, String> {
    let started: Started = post(
        "/api/generate/start",
        json!({ "source": source, "name": name, "verify": verify }),
    )
    .await?;
    Ok(started.job)
}

/// What the server can run: solver backend and device, CalculiX (ADR-023).
pub async fn generate_capabilities() -> Result<Value, String> {
    get("/api/generate/capabilities").await
}

pub async fn generate_status(job: &str) -> Result<GenerateJob, String> {
    let raw: Value = get(&format!("/api/generate/{job}")).await?;
    let mut parsed: GenerateJob =
        serde_json::from_value(raw.clone()).map_err(|e| format!("réponse illisible : {e}"))?;
    parsed.raw = raw;
    Ok(parsed)
}

pub async fn generate_cancel(job: &str) -> Result<Value, String> {
    post(&format!("/api/generate/{job}/cancel"), json!({})).await
}

pub async fn generate_regions(source: &str, name: &str) -> Result<Value, String> {
    post(
        "/api/generate/regions",
        json!({ "source": source, "name": name }),
    )
    .await
}

// ---- library of reference objects -------------------------------------------

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct LibraryItem {
    pub id: String,
    pub label: String,
    pub category: String,
    pub source: String,
    pub note: String,
    pub envelope: Option<String>,
    pub snippet: String,
}

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct Inserted {
    pub source: String,
    pub ok: bool,
}

pub async fn library() -> Result<Vec<LibraryItem>, String> {
    get("/api/library").await
}

pub async fn library_insert(source: &str, id: &str) -> Result<Inserted, String> {
    post("/api/library/insert", json!({ "source": source, "id": id })).await
}

// ---- Klipper printers (Moonraker, relayed by the API) -----------------------

/// Address and optional API key of a Klipper printer (Mainsail's address works).
#[derive(Clone, Debug, PartialEq, Default, Deserialize, Serialize)]
pub struct PrinterConf {
    pub url: String,
    pub api_key: String,
}

impl PrinterConf {
    fn json(&self) -> Value {
        let key = (!self.api_key.trim().is_empty()).then(|| self.api_key.trim().to_string());
        json!({ "url": self.url.trim(), "api_key": key })
    }
}

/// The default printer address and the slicer found on the API's computer.
pub async fn printer_config() -> Result<Value, String> {
    get("/api/printer/config").await
}

pub async fn printer_status(conf: &PrinterConf) -> Result<Value, String> {
    post("/api/printer/status", conf.json()).await
}

/// Slice one printed part of the program and send it; `start` also starts the print.
pub async fn printer_print(
    conf: &PrinterConf,
    source: &str,
    path: &str,
    start: bool,
) -> Result<Value, String> {
    let mut body = conf.json();
    body["source"] = json!(source);
    body["path"] = json!(path);
    body["start"] = json!(start);
    post("/api/printer/print", body).await
}

/// Send a G-code file sliced elsewhere.
pub async fn printer_gcode(
    conf: &PrinterConf,
    name: &str,
    gcode_base64: &str,
    start: bool,
) -> Result<Value, String> {
    let mut body = conf.json();
    body["name"] = json!(name);
    body["gcode_base64"] = json!(gcode_base64);
    body["start"] = json!(start);
    post("/api/printer/gcode", body).await
}

/// Pause, resume or cancel the current print.
pub async fn printer_control(conf: &PrinterConf, action: &str) -> Result<Value, String> {
    let mut body = conf.json();
    body["action"] = json!(action);
    post("/api/printer/control", body).await
}

// ---- 3D scans (ADR-030) -------------------------------------------------------

/// Re-run the repair of an uploaded scan with other options (unit, axes, turns).
pub async fn scan_prepare(upload: &str, options: Value) -> Result<Value, String> {
    post(
        "/api/scan/prepare",
        json!({ "upload": upload, "options": options }),
    )
    .await
}

/// Write the scan and its library entry (`compiler/library/<id>.ptah`).
pub async fn scan_save(upload: &str, options: Value, meta: Value) -> Result<Value, String> {
    post(
        "/api/scan/save",
        json!({ "upload": upload, "options": options, "meta": meta }),
    )
    .await
}

/// Files the scanner's software exported to the scan inbox folder.
pub async fn scan_inbox() -> Result<Value, String> {
    get("/api/scan/inbox").await
}

pub async fn scan_from_inbox(name: &str) -> Result<Value, String> {
    let encoded: String = name
        .bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                (b as char).to_string()
            }
            _ => format!("%{b:02X}"),
        })
        .collect();
    post(&format!("/api/scan/inbox/{encoded}"), json!({})).await
}

// ---- boards: an order made in the background, and a board to talk to ----------

/// An order as the server sees it; what it says of each board stays as raw JSON.
#[derive(Clone, Debug, Default, PartialEq, Deserialize)]
pub struct Order {
    pub id: String,
    /// queued, running, done, failed or stopped.
    pub state: String,
    pub said: Vec<Said>,
    pub seconds: f64,
    pub boards: Vec<Value>,
    pub diagnostics: Vec<Value>,
    pub error: String,
}

/// What an order was doing: a board and one of its steps.
#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct Said {
    pub board: String,
    pub step: String,
}

impl Order {
    pub fn running(&self) -> bool {
        matches!(self.state.as_str(), "queued" | "running")
    }
}

/// What the server lacks to make a board, with how to install it.
pub async fn board_tools() -> Result<Value, String> {
    get("/api/board/tools").await
}

pub async fn order_start(source: &str) -> Result<String, String> {
    let started: Started = post("/api/board/order", json!({ "source": source })).await?;
    Ok(started.job)
}

pub async fn order_status(job: &str) -> Result<Order, String> {
    get(&format!("/api/board/order/{job}")).await
}

pub async fn order_stop(job: &str) -> Result<Value, String> {
    post(&format!("/api/board/order/{job}/stop"), json!({})).await
}

/// The boards that are plugged into the computer of the server.
pub async fn talk_ports() -> Result<Value, String> {
    get("/api/board/ports").await
}

/// Switches a virtual board on or, at a port, finds the real one.
pub async fn talk_start(source: &str, port: Option<&str>) -> Result<Value, String> {
    post("/api/board/talk", json!({ "source": source, "port": port })).await
}

pub async fn talk_now(talk: &str) -> Result<Value, String> {
    get(&format!("/api/board/talk/{talk}")).await
}

pub async fn talk_act(talk: &str, what: Value) -> Result<Value, String> {
    post(&format!("/api/board/talk/{talk}"), what).await
}

pub async fn talk_stop(talk: &str) -> Result<Value, String> {
    post(&format!("/api/board/talk/{talk}/stop"), json!({})).await
}
