//! The board as the search sees it, and what it costs.

/// x0, y0, x1, y1, in mm.
pub type Rect = [f64; 4];
/// x and y, in mm.
pub type Point = (f64, f64);

/// A distance under which two things only touch, mm.
pub const EPS: f64 = 1e-6;
/// A pad that no net of the choices may take.
const BLOCKED: i32 = -1;
/// A pad without a net.
const FREE: i32 = -2;

/// What each part of the cost weighs and how the search goes, in the order of the numbers.
#[derive(Clone, Copy, Debug)]
pub struct Rules {
    /// To the edge, and to the pads that come through from the other side, mm.
    pub clearance: f64,
    /// Per mm² of overlap.
    pub overlap: f64,
    /// Per mm out of the board.
    pub outside: f64,
    /// Per pair of connections that cross.
    pub crossing: f64,
    /// Per mm between two pads to keep near each other.
    pub near: f64,
    /// Per mm beyond the distance that they accept.
    pub far: f64,
    /// Per mm² of copper under a current.
    pub copper: f64,
    /// Per mm² taken from the room of the tracks.
    pub crowd: f64,
    /// Per mm of a plane.
    pub plane: f64,
    /// Of the final positions, mm.
    pub grid: f64,
    /// Share of the tries that change a pin.
    pub exchanges: f64,
    /// Tries between two times that all the free pins are given again.
    pub matches: f64,
    /// Share of the tries that change the places of two parts.
    pub swaps: f64,
    /// Share of those that move a part with its neighbours.
    pub groups: f64,
    /// Share of those that turn a part.
    pub turns: f64,
    /// Share of those that bring a part next to one it is joined to.
    pub jumps: f64,
    /// The temperature at the start.
    pub hot: f64,
    /// The one before the parts settle.
    pub cold: f64,
    /// How far the small moves go at the start, over the size of the board.
    pub far_moves: f64,
    /// How far they go at the end.
    pub near_moves: f64,
    /// How many tries.
    pub tries: f64,
    /// Another number, another board.
    pub seed: f64,
}

/// How many numbers [`Rules`] takes.
const RULES: usize = 22;

/// A part of the board.
#[derive(Clone, Debug)]
pub struct Part {
    /// Not to be moved.
    pub fixed: bool,
    side: usize,
    /// Its kind of package: what the machine asks around it.
    kind: usize,
    /// Its centre.
    pub at: Point,
    /// Quarter turns added to the rotation of the program.
    pub turns: usize,
    size: Point,
    /// Its centre from its origin, for each turn.
    offset: [Point; 4],
    room: f64,
    /// Around its pads that go through the board, from its centre, for each turn.
    drilled: Option<[Rect; 4]>,
    pads: Vec<[Point; 4]>,
}

/// A place to leave free.
#[derive(Clone, Copy, Debug)]
struct Obstacle {
    side: usize, // 2: both
    gap: f64,
    rect: Rect,
}

/// A pin that a net may take.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Pin {
    /// Its part.
    pub part: usize,
    /// Its pad.
    pub pad: usize,
    /// The work it does; negative when any number of pins may do it.
    pub work: i64,
}

/// Who has a pin.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Holder {
    /// It is free.
    Nobody,
    /// The net of this choice, which may leave it.
    Choice(usize),
    /// A net that stays there.
    Other,
}

/// A net whose pin is free.
#[derive(Clone, Debug)]
pub struct Choice {
    /// Its number.
    pub net: usize,
    /// The pin it has.
    pub given: Pin,
    /// Those it may take.
    pub pins: Vec<Pin>,
}

/// Two pads to keep near each other: a capacitor, and the supply pin it serves.
#[derive(Clone, Copy, Debug)]
struct Pair {
    part: usize,
    pad: usize,
    other: usize,
    end: usize,
    most: f64,
}

/// Which numbers were seen since the last time it was cleared.
#[derive(Clone, Debug, Default)]
struct Seen {
    marks: Vec<u32>,
    now: u32,
}

impl Seen {
    fn new(count: usize) -> Self {
        Self {
            marks: vec![0; count],
            now: 0,
        }
    }

    fn clear(&mut self) {
        self.now += 1;
    }

    /// `true` the first time only.
    fn first(&mut self, k: usize) -> bool {
        let new = !self.has(k);
        self.marks[k] = self.now;
        new
    }

    fn has(&self, k: usize) -> bool {
        self.marks[k] == self.now
    }
}

/// How many rectangles are looked at together.
const BLOCK: usize = 16;
/// What the rounding of small numbers may hide, mm.
const HAIR: f64 = 1e-3;

/// Many rectangles, laid so that the processor looks at several of them at once.
struct Field {
    blocks: Vec<[[f32; BLOCK]; 4]>,
}

impl Field {
    fn new(count: usize) -> Self {
        let nowhere = [
            f32::INFINITY,
            f32::INFINITY,
            f32::NEG_INFINITY,
            f32::NEG_INFINITY,
        ];
        Self {
            blocks: vec![nowhere.map(|v| [v; BLOCK]); count.div_ceil(BLOCK)],
        }
    }

    /// Puts a rectangle, wider by a margin on each side.
    fn set(&mut self, k: usize, rect: &Rect, margin: f64) {
        let (block, m) = (&mut self.blocks[k / BLOCK], margin + HAIR);
        let wide = [rect[0] - m, rect[1] - m, rect[2] + m, rect[3] + m];
        for (row, v) in block.iter_mut().zip(wide) {
            row[k % BLOCK] = v as f32;
        }
    }

    /// The rectangles that may touch this one, wider by a margin on each side.
    fn near(&self, rect: &Rect, margin: f64, mut job: impl FnMut(usize)) {
        let r = [
            (rect[0] - margin) as f32,
            (rect[1] - margin) as f32,
            (rect[2] + margin) as f32,
            (rect[3] + margin) as f32,
        ];
        for (b, [x0, y0, x1, y1]) in self.blocks.iter().enumerate() {
            let mut hit = [false; BLOCK];
            for i in 0..BLOCK {
                hit[i] = (x0[i] < r[2]) & (x1[i] > r[0]) & (y0[i] < r[3]) & (y1[i] > r[1]);
            }
            if hit == [false; BLOCK] {
                continue;
            }
            for (i, _) in hit.iter().enumerate().filter(|h| *h.1) {
                job(b * BLOCK + i);
            }
        }
    }
}

/// A connection of a net: its two ends among the pads of the net, and where it goes.
#[derive(Clone, Copy, Debug, Default)]
struct Line {
    ends: (usize, usize),
    at: Rect,
    around: Rect,
}

impl Line {
    fn new(ends: (usize, usize), a: Point, b: Point) -> Self {
        Self {
            ends,
            at: [a.0, a.1, b.0, b.1],
            around: [a.0.min(b.0), a.1.min(b.1), a.0.max(b.0), a.1.max(b.1)],
        }
    }
}

/// What a try changes, to keep it or to take it back.
#[derive(Default)]
struct Changed {
    lines: Vec<(usize, Line)>, // the lines that differ, and what they were or will be
    lengths: Vec<(usize, f64)>, // the nets, the same way
    items: Vec<(usize, usize, f64)>, // the costs that differ: which list, which one, how much
}

/// The parts, the nets as trees of segments, and the cost of a state.
pub struct Problem {
    /// What counts.
    pub rules: Rules,
    /// How many times its price an overlap, or a part outside, costs at this moment.
    pub hard: f64,
    /// What to keep between two parts on one side, by their kinds, mm.
    gaps: Vec<Vec<f64>>,
    /// The most that each kind asks, whatever the other part is.
    widest: Vec<f64>,
    outline: Vec<Point>,
    boxed: bool,
    /// Around the board.
    pub extent: Rect,
    /// The parts.
    pub parts: Vec<Part>,
    boxes: Vec<Rect>,
    drills: Vec<Option<Rect>>,
    field: Field, // the parts, with the room that each asks for
    obstacles: Vec<Obstacle>,
    /// The pads that each net joins: part and pad.
    pub nets: Vec<Vec<(usize, usize)>>,
    /// The nets of each part.
    pub nets_of: Vec<Vec<usize>>,
    spans: Vec<(usize, usize)>,
    lines: Vec<Line>,
    lines_field: Field,
    owner: Vec<usize>, // the net of each line
    lengths: Vec<f64>,
    planes: Vec<Vec<usize>>,
    planes_of: Vec<Vec<usize>>,
    /// The nets whose pin is free.
    pub choices: Vec<Choice>,
    /// The choice of a net.
    choice_of: Vec<Option<usize>>,
    first_pad: Vec<usize>,
    holder: Vec<i32>, // of each pad of each part
    taken: Vec<i32>,  // how many nets have each work
    pairs: Vec<Pair>,
    pairs_of: Vec<Vec<usize>>,
    flows: Vec<(f64, Vec<(usize, usize)>)>,
    flows_of: Vec<Vec<usize>>,
    costs: [Vec<f64>; 3], // of the pairs, the flows and the planes
    changed: Changed,
    seen_nets: Seen,
    seen_items: [Seen; 3],
    joined: Seen,     // two pads of a net, in its new tree
    stays: Seen,      // the same, when the line is there already
    free: Vec<usize>, // the lines of the old tree that go
    rank: Vec<usize>, // of a line among those that change; 0: it does not
    tree: Tree,
}

/// Reads the numbers one after the other.
struct Reader<'a>(std::slice::Iter<'a, f64>);

impl Reader<'_> {
    fn real(&mut self) -> f64 {
        *self.0.next().expect("numbers are missing")
    }

    fn whole(&mut self) -> usize {
        self.real() as usize
    }

    fn point(&mut self) -> Point {
        (self.real(), self.real())
    }

    fn rect(&mut self) -> Rect {
        [self.real(), self.real(), self.real(), self.real()]
    }

    fn pad(&mut self) -> (usize, usize) {
        (self.whole(), self.whole())
    }

    fn pin(&mut self) -> Pin {
        let (part, pad) = self.pad();
        let work = self.real() as i64;
        Pin { part, pad, work }
    }

    fn list<T>(&mut self, one: impl Fn(&mut Self) -> T) -> Vec<T> {
        (0..self.whole()).map(|_| one(self)).collect()
    }

    fn rules(&mut self) -> Rules {
        let v: Vec<f64> = (0..RULES).map(|_| self.real()).collect();
        Rules {
            clearance: v[0],
            overlap: v[1],
            outside: v[2],
            crossing: v[3],
            near: v[4],
            far: v[5],
            copper: v[6],
            crowd: v[7],
            plane: v[8],
            grid: v[9],
            exchanges: v[10],
            matches: v[11],
            swaps: v[12],
            groups: v[13],
            turns: v[14],
            jumps: v[15],
            hot: v[16],
            cold: v[17],
            far_moves: v[18],
            near_moves: v[19],
            tries: v[20],
            seed: v[21],
        }
    }

    fn part(&mut self) -> Part {
        let (fixed, side, kind) = (self.real() > 0.0, self.whole(), self.whole());
        let (at, turns) = (self.point(), self.whole() % 4);
        let (size, offset) = (self.point(), self.point());
        let room = self.real();
        let drilled = (self.real() > 0.0).then(|| {
            let r = self.rect();
            [0, 1, 2, 3].map(|t| {
                let ((ax, ay), (bx, by)) = (turned((r[0], r[1]), t), turned((r[2], r[3]), t));
                [ax.min(bx), ay.min(by), ax.max(bx), ay.max(by)]
            })
        });
        Part {
            fixed,
            side,
            kind,
            at,
            turns,
            size,
            offset: four(offset),
            room,
            drilled,
            pads: self.list(|r| four(r.point())),
        }
    }
}

fn turned((mut x, mut y): Point, turns: usize) -> Point {
    for _ in 0..turns {
        (x, y) = (-y, x);
    }
    (x, y)
}

fn four(p: Point) -> [Point; 4] {
    [0, 1, 2, 3].map(|t| turned(p, t))
}

fn length(a: Point, b: Point) -> f64 {
    let (x, y) = (a.0 - b.0, a.1 - b.1);
    (x * x + y * y).sqrt()
}

/// The area of an overlap this wide and high; none under a hair.
fn area(x: f64, y: f64) -> f64 {
    if x > EPS && y > EPS { x * y } else { 0.0 }
}

/// How much two rectangles share along x and along y; negative: how far they are.
fn shared(a: &Rect, b: &Rect) -> Point {
    (
        a[2].min(b[2]) - a[0].max(b[0]),
        a[3].min(b[3]) - a[1].max(b[1]),
    )
}

/// Whether two segments cross; not when they only touch.
fn crosses(a: &Rect, b: &Rect) -> bool {
    let (ux, uy) = (a[2] - a[0], a[3] - a[1]);
    let s0 = ux * (b[1] - a[1]) - uy * (b[0] - a[0]);
    let s1 = ux * (b[3] - a[1]) - uy * (b[2] - a[0]);
    if s0 * s1 >= -1e-9 {
        return false;
    }
    let (vx, vy) = (b[2] - b[0], b[3] - b[1]);
    let t0 = vx * (a[1] - b[1]) - vy * (a[0] - b[0]);
    let t1 = vx * (a[3] - b[1]) - vy * (a[2] - b[0]);
    t0 * t1 < -1e-9
}

/// The shortest tree that joins a few points.
#[derive(Default)]
struct Tree {
    points: Vec<Point>,
    left: Vec<(f64, usize, usize)>, // how far, which one, from which one
    edges: Vec<(usize, usize)>,     // the numbers of two points, the smallest first
}

impl Tree {
    /// Finds the tree of these points (Prim); its length.
    fn join(&mut self, points: impl Iterator<Item = Point>) -> f64 {
        self.points.clear();
        self.points.extend(points);
        self.edges.clear();
        self.left.clear();
        let points = &self.points;
        let far = |a: Point, b: Point| (a.0 - b.0) * (a.0 - b.0) + (a.1 - b.1) * (a.1 - b.1);
        let (mut total, mut next) = (0.0, (f64::INFINITY, 0));
        for k in 1..points.len() {
            let d = far(points[0], points[k]);
            self.left.push((d, k, 0));
            if d < next.0 {
                next = (d, k - 1);
            }
        }
        while !self.left.is_empty() {
            let (d, k, from) = self.left.swap_remove(next.1);
            self.edges.push((k.min(from), k.max(from)));
            total += d.sqrt();
            next = (f64::INFINITY, 0);
            let here = points[k];
            for (i, one) in self.left.iter_mut().enumerate() {
                let d = far(here, points[one.1]);
                if d < one.0 {
                    (one.0, one.2) = (d, k);
                }
                if one.0 < next.0 {
                    next = (one.0, i);
                }
            }
        }
        total
    }
}

/// Whether a point is inside a polygon.
fn inside(poly: &[Point], (x, y): Point) -> bool {
    let mut well = false;
    let mut before = poly[poly.len() - 1];
    for &(bx, by) in poly {
        let (ax, ay) = before;
        if (by > y) != (ay > y) && x < (ax - bx) * (y - by) / (ay - by) + bx {
            well = !well;
        }
        before = (bx, by);
    }
    well
}

/// How far a point is from the sides of a polygon.
fn from_edge(poly: &[Point], (x, y): Point) -> f64 {
    let mut best = f64::INFINITY;
    let mut a = poly[poly.len() - 1];
    for &b in poly {
        let (vx, vy) = (b.0 - a.0, b.1 - a.1);
        let n = vx * vx + vy * vy;
        let t = if n == 0.0 {
            0.0
        } else {
            (((x - a.0) * vx + (y - a.1) * vy) / n).clamp(0.0, 1.0)
        };
        best = best.min(length((x, y), (a.0 + t * vx, a.1 + t * vy)));
        a = b;
    }
    best
}

impl Part {
    /// Its size as it is turned.
    pub fn size(&self, turns: usize) -> Point {
        if turns % 2 == 1 {
            (self.size.1, self.size.0)
        } else {
            self.size
        }
    }

    fn pad(&self, k: usize) -> Point {
        let (x, y) = self.pads[k][self.turns];
        (self.at.0 + x, self.at.1 + y)
    }

    fn rect(&self, (x, y): Point, turns: usize) -> Rect {
        let (w, h) = self.size(turns);
        [x - w / 2.0, y - h / 2.0, x + w / 2.0, y + h / 2.0]
    }

    /// Whether they are on the same side of the board.
    pub fn on_side_of(&self, other: &Self) -> bool {
        self.side == other.side
    }

    /// The nearest centre whose origin is on the grid.
    pub fn snapped(&self, (x, y): Point, turns: usize, grid: f64) -> Point {
        let (ox, oy) = self.offset[turns];
        let snap = |v: f64| (v / grid).round() * grid;
        (snap(x - ox) + ox, snap(y - oy) + oy)
    }

    fn drill(&self, (x, y): Point, turns: usize) -> Option<Rect> {
        self.drilled
            .map(|d| d[turns])
            .map(|d| [x + d[0], y + d[1], x + d[2], y + d[3]])
    }
}

impl Problem {
    /// The board from its numbers.
    pub fn read(numbers: &[f64]) -> Self {
        let mut r = Reader(numbers.iter());
        let rules = r.rules();
        let gaps = r.list(|r| r.list(Reader::real));
        let most = |row: &Vec<f64>| row.iter().fold(rules.clearance, |a, &b| a.max(b));
        let widest = gaps.iter().map(most).collect();
        let outline = r.list(Reader::point);
        let parts = r.list(Reader::part);
        let obstacles = r.list(|r| Obstacle {
            side: r.whole(),
            gap: r.real(),
            rect: r.rect(),
        });
        let nets = r.list(|r| r.list(Reader::pad));
        let planes = r.list(|r| r.list(Reader::whole));
        let taken = r.list(|r| r.real() as i32);
        let choices = r.list(|r| Choice {
            net: r.whole(),
            given: r.pin(),
            pins: r.list(Reader::pin),
        });
        let blocked = r.list(Reader::pad);
        let pairs = r.list(|r| Pair {
            part: r.whole(),
            pad: r.whole(),
            other: r.whole(),
            end: r.whole(),
            most: r.real(),
        });
        let flows = r.list(|r| (r.real(), r.list(Reader::pad)));

        let count = parts.len();
        let of = |lists: &mut dyn Iterator<Item = Vec<usize>>| {
            let mut out = vec![Vec::new(); count];
            for (k, list) in lists.enumerate() {
                for i in list {
                    if out[i].last() != Some(&k) && !out[i].contains(&k) {
                        out[i].push(k);
                    }
                }
            }
            out
        };
        let first = |pads: &[(usize, usize)]| pads.iter().map(|p| p.0).collect::<Vec<_>>();
        let nets_of = of(&mut nets.iter().map(|n: &Vec<_>| first(n)));
        let planes_of = of(&mut planes.iter().cloned());
        let pairs_of = of(&mut pairs.iter().map(|p: &Pair| vec![p.part, p.other]));
        let flows_of = of(&mut flows.iter().map(|f: &(f64, Vec<_>)| first(&f.1)));
        let mut spans = Vec::new();
        let mut owner = Vec::new();
        for (n, net) in nets.iter().enumerate() {
            spans.push((owner.len(), owner.len() + net.len() - 1));
            owner.extend(vec![n; net.len() - 1]);
        }
        let most = nets.iter().map(Vec::len).max().unwrap_or(0);
        let mut first_pad = vec![0];
        for p in &parts {
            first_pad.push(first_pad[first_pad.len() - 1] + p.pads.len());
        }
        let mut holder = vec![FREE; first_pad[count]];
        for (i, k) in blocked {
            holder[first_pad[i] + k] = BLOCKED;
        }
        let mut choice_of = vec![None; nets.len()];
        for (c, choice) in choices.iter().enumerate() {
            choice_of[choice.net] = Some(c);
            holder[first_pad[choice.given.part] + choice.given.pad] = choice.net as i32;
        }
        let ends = |v: &dyn Fn(&Point) -> f64| {
            outline
                .iter()
                .map(v)
                .fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), x| {
                    (a.min(x), b.max(x))
                })
        };
        let (x, y) = (ends(&|p| p.0), ends(&|p| p.1));
        let on = |v: f64, (a, b): Point| v == a || v == b;
        let mut out = Self {
            hard: 1.0,
            boxed: outline.len() == 4 && outline.iter().all(|p| on(p.0, x) && on(p.1, y)),
            extent: [x.0, y.0, x.1, y.1],
            field: Field::new(count),
            boxes: parts.iter().map(|p| p.rect(p.at, p.turns)).collect(),
            drills: parts.iter().map(|p| p.drill(p.at, p.turns)).collect(),
            lines: vec![Line::default(); owner.len()],
            lines_field: Field::new(owner.len()),
            rank: vec![0; owner.len()],
            owner,
            lengths: vec![0.0; nets.len()],
            costs: [pairs.len(), flows.len(), planes.len()].map(|n| vec![0.0; n]),
            changed: Changed::default(),
            seen_nets: Seen::new(nets.len()),
            seen_items: [pairs.len(), flows.len(), planes.len()].map(Seen::new),
            joined: Seen::new(most * most),
            stays: Seen::new(most * most),
            free: Vec::new(),
            tree: Tree::default(),
            rules,
            gaps,
            widest,
            outline,
            parts,
            obstacles,
            nets,
            nets_of,
            spans,
            planes,
            planes_of,
            choices,
            choice_of,
            first_pad,
            holder,
            taken,
            pairs,
            pairs_of,
            flows,
            flows_of,
        };
        for i in 0..count {
            out.put(i, out.parts[i].at, out.parts[i].turns);
        }
        out.draw_all();
        out
    }

    /// Draws every net and counts every cost again.
    pub fn draw_all(&mut self) {
        let nets: Vec<usize> = (0..self.nets.len()).collect();
        let parts: Vec<usize> = (0..self.parts.len()).collect();
        self.draw(&nets);
        self.turn_over();
        self.bodies_after(&parts);
        self.keep();
    }

    /// Where each part is and how it is turned, then the pin of each choice, from 0; -1 for the
    /// one it had when it is not among those it may take.
    pub fn write(&self) -> Vec<f64> {
        let mut out = Vec::new();
        for p in &self.parts {
            out.extend([p.at.0, p.at.1, p.turns as f64]);
        }
        for c in &self.choices {
            let k = c.pins.iter().position(|&p| p == c.given);
            out.push(k.map_or(-1.0, |k| k as f64));
        }
        out
    }

    // ---- where things are ---------------------------------------------------------------

    /// Where a pad is.
    pub fn pad(&self, part: usize, pad: usize) -> Point {
        self.parts[part].pad(pad)
    }

    /// Puts a part somewhere; its nets are not drawn again.
    pub fn put(&mut self, i: usize, at: Point, turns: usize) {
        let p = &mut self.parts[i];
        (p.at, p.turns) = (at, turns);
        self.boxes[i] = p.rect(at, turns);
        self.drills[i] = p.drill(at, turns);
        let margin = p.room + self.widest[p.kind] / 2.0;
        self.field.set(i, &self.boxes[i], margin);
    }

    // ---- the connections ----------------------------------------------------------------

    /// Draws these nets again, beside the present drawing: how much longer they get.
    pub fn draw(&mut self, nets: &[usize]) -> f64 {
        self.changed.lines.clear();
        self.changed.lengths.clear();
        let mut longer = 0.0;
        for &n in nets {
            let parts = &self.parts;
            let total = self
                .tree
                .join(self.nets[n].iter().map(|&(i, k)| parts[i].pad(k)));
            longer += total - self.lengths[n];
            self.changed.lengths.push((n, total));
            // A line that both trees have stays; each new one takes the place of one that goes.
            let (points, count) = (&self.tree.points, self.tree.points.len());
            self.joined.clear();
            self.stays.clear();
            self.free.clear();
            for &(a, b) in &self.tree.edges {
                self.joined.first(a * count + b);
            }
            for k in self.spans[n].0..self.spans[n].1 {
                let (a, b) = self.lines[k].ends;
                let (from, to) = (points[a], points[b]);
                let there = self.lines[k].at == [from.0, from.1, to.0, to.1];
                if there && self.joined.has(a * count + b) {
                    self.stays.first(a * count + b);
                } else {
                    self.free.push(k);
                }
            }
            let mut free = self.free.iter();
            for &(a, b) in &self.tree.edges {
                if !self.stays.has(a * count + b)
                    && let Some(&k) = free.next()
                {
                    let line = Line::new((a, b), points[a], points[b]);
                    self.changed.lines.push((k, line));
                }
            }
        }
        longer
    }

    /// The crossings of the lines that change: with all the others, and with each other once.
    pub fn crossings(&mut self) -> u32 {
        for (x, &(k, _)) in self.changed.lines.iter().enumerate() {
            self.rank[k] = x + 1;
        }
        let mut found = 0;
        for (x, &(k, _)) in self.changed.lines.iter().enumerate() {
            let (line, n) = (&self.lines[k], self.owner[k]);
            self.lines_field.near(&line.around, 0.0, |t| {
                let new = self.owner[t] != n && !(1..=x).contains(&self.rank[t]);
                found += u32::from(new && crosses(&line.at, &self.lines[t].at));
            });
        }
        for &(k, _) in &self.changed.lines {
            self.rank[k] = 0;
        }
        found
    }

    /// Puts the new drawing in the place of the old one; done twice, nothing has changed.
    pub fn turn_over(&mut self) {
        for (k, line) in &mut self.changed.lines {
            std::mem::swap(line, &mut self.lines[*k]);
            self.lines_field.set(*k, &self.lines[*k].around, 0.0);
        }
        for (n, length) in &mut self.changed.lengths {
            std::mem::swap(length, &mut self.lengths[*n]);
        }
    }

    /// Keeps the costs that [`Self::bodies_after`] found.
    pub fn keep(&mut self) {
        for &(list, k, cost) in &self.changed.items {
            self.costs[list][k] = cost;
        }
    }

    /// The nets that these parts are on, none twice.
    pub fn nets_on(&mut self, moved: &[usize], out: &mut Vec<usize>) {
        out.clear();
        self.seen_nets.clear();
        for &i in moved {
            for &n in &self.nets_of[i] {
                if self.seen_nets.first(n) {
                    out.push(n);
                }
            }
        }
    }

    // ---- the pins -----------------------------------------------------------------------

    fn held(&self, pin: Pin) -> i32 {
        self.holder[self.first_pad[pin.part] + pin.pad]
    }

    /// Who has this pin.
    pub fn who(&self, pin: Pin) -> Holder {
        match self.held(pin) {
            FREE => Holder::Nobody,
            BLOCKED => Holder::Other,
            n => self.choice_of[n as usize].map_or(Holder::Other, Holder::Choice),
        }
    }

    /// Whether choice `c` may take this pin, once it has left its own and `instead` is given
    /// back: a work with a name serves once.
    pub fn may(&self, c: usize, pin: Pin, instead: Option<Pin>) -> bool {
        if pin.work < 0 {
            return true;
        }
        let back = [Some(self.choices[c].given), instead];
        let back = back.iter().flatten().filter(|p| p.work == pin.work).count();
        self.taken[pin.work as usize] - back as i32 <= 0
    }

    /// Choice `c` leaves its pin for this one; its net is not drawn again.
    pub fn give(&mut self, c: usize, pin: Pin) {
        let (net, old) = (self.choices[c].net, self.choices[c].given);
        let slot = self.first_pad[old.part] + old.pad;
        if self.holder[slot] == net as i32 {
            self.holder[slot] = FREE;
        }
        for (p, more) in [(old, -1), (pin, 1)] {
            if p.work >= 0 {
                self.taken[p.work as usize] += more;
            }
        }
        self.holder[self.first_pad[pin.part] + pin.pad] = net as i32;
        self.choices[c].given = pin;
        let ends = &mut self.nets[net];
        if let Some(end) = ends.iter_mut().find(|e| **e == (old.part, old.pad)) {
            *end = (pin.part, pin.pad);
        }
        if pin.part != old.part {
            if ends.iter().all(|e| e.0 != old.part) {
                self.nets_of[old.part].retain(|&n| n != net);
            }
            if !self.nets_of[pin.part].contains(&net) {
                self.nets_of[pin.part].push(net);
            }
        }
    }

    // ---- what the bodies cost -----------------------------------------------------------

    /// How far a part goes out of the board, with the clearance.
    fn outside(&self, rect: &Rect) -> f64 {
        let (c, e) = (self.rules.clearance, &self.extent);
        let r = [rect[0] - c, rect[1] - c, rect[2] + c, rect[3] + c];
        if self.boxed {
            return (e[0] - r[0]).max(0.0)
                + (e[1] - r[1]).max(0.0)
                + (r[2] - e[2]).max(0.0)
                + (r[3] - e[3]).max(0.0);
        }
        let middle = (r[0] + r[2]) / 2.0;
        [
            (r[0], r[1]),
            (r[2], r[1]),
            (r[2], r[3]),
            (r[0], r[3]),
            (middle, r[1]),
            (middle, r[3]),
        ]
        .iter()
        .filter(|&&p| !inside(&self.outline, p))
        .map(|&p| from_edge(&self.outline, p))
        .sum()
    }

    /// The area that part `i` shares with the others, and the room it takes from tracks.
    pub fn pressed(&self, i: usize) -> Point {
        let (p, gap) = (&self.parts[i], self.rules.clearance);
        let (rect, mine, asked) = (&self.boxes[i], &self.drills[i], &self.gaps[p.kind]);
        let (mut over, mut crowd) = (0.0, 0.0);
        self.field
            .near(rect, p.room + self.widest[p.kind] / 2.0, |j| {
                if j == i {
                    return;
                }
                let (q, other) = (&self.parts[j], &self.boxes[j]);
                let (x, y) = shared(rect, other);
                if q.side == p.side {
                    let gap = asked[q.kind];
                    let wide = gap + p.room + q.room;
                    over += area(x + gap, y + gap);
                    crowd += area(x + wide, y + wide);
                    return;
                }
                if let Some(theirs) = &self.drills[j] {
                    let (x, y) = shared(rect, theirs);
                    over += area(x + gap, y + gap);
                }
                if let Some(mine) = mine {
                    let (x, y) = shared(mine, other);
                    over += area(x + gap, y + gap);
                }
            });
        for o in &self.obstacles {
            if o.side == 2 || o.side == p.side {
                let (x, y) = shared(rect, &o.rect);
                over += area(x + o.gap, y + o.gap);
            }
        }
        (over, crowd)
    }

    /// Whether part `i` may stay where it is: the first thing in its way is enough to say no.
    pub fn legal(&self, i: usize) -> bool {
        let (p, gap) = (&self.parts[i], self.rules.clearance);
        let (rect, mine, asked) = (&self.boxes[i], &self.drills[i], &self.gaps[p.kind]);
        let hits = |a: &Rect, b: &Rect, gap: f64| {
            let (x, y) = shared(a, b);
            area(x + gap, y + gap) > 0.0
        };
        self.outside(rect) <= EPS
            && !self
                .obstacles
                .iter()
                .any(|o| (o.side == 2 || o.side == p.side) && hits(rect, &o.rect, o.gap))
            && {
                let mut free = true;
                self.field.near(rect, self.widest[p.kind] / 2.0, |j| {
                    let other = &self.boxes[j];
                    let bumps = if self.parts[j].side == p.side {
                        j != i && hits(rect, other, asked[self.parts[j].kind])
                    } else {
                        self.drills[j].is_some_and(|theirs| hits(rect, &theirs, gap))
                            || mine.is_some_and(|mine| hits(&mine, other, gap))
                    };
                    free &= !bumps;
                });
                free
            }
    }

    fn pair(&self, k: usize) -> f64 {
        let p = self.pairs[k];
        let far = length(self.pad(p.part, p.pad), self.pad(p.other, p.end));
        self.rules.near * far + self.rules.far * (far - p.most).max(0.0)
    }

    fn copper(&mut self, k: usize) -> f64 {
        let ((width, ways), parts) = (&self.flows[k], &self.parts);
        width * self.tree.join(ways.iter().map(|&(i, k)| parts[i].pad(k)))
    }

    fn spread(&self, k: usize) -> f64 {
        let mut r = [
            f64::INFINITY,
            f64::INFINITY,
            f64::NEG_INFINITY,
            f64::NEG_INFINITY,
        ];
        for &i in &self.planes[k] {
            let (x, y) = self.parts[i].at;
            r = [r[0].min(x), r[1].min(y), r[2].max(x), r[3].max(y)];
        }
        r[2] - r[0] + r[3] - r[1]
    }

    fn loose(&self, moved: &[usize]) -> f64 {
        moved
            .iter()
            .map(|&i| {
                let (over, crowd) = self.pressed(i);
                let bad =
                    self.rules.overlap * over + self.rules.outside * self.outside(&self.boxes[i]);
                self.hard * bad + self.rules.crowd * crowd
            })
            .sum()
    }

    /// What these parts cost where they are, their signals left out.
    pub fn bodies(&mut self, moved: &[usize]) -> f64 {
        let mut total = self.loose(moved);
        self.seen_items.iter_mut().for_each(Seen::clear);
        for &i in moved {
            let lists = [&self.pairs_of[i], &self.flows_of[i], &self.planes_of[i]];
            for (list, items) in lists.into_iter().enumerate() {
                for &k in items {
                    if self.seen_items[list].first(k) {
                        total += self.costs[list][k];
                    }
                }
            }
        }
        total
    }

    /// The same once they have moved: [`Self::keep`] makes it last.
    pub fn bodies_after(&mut self, moved: &[usize]) -> f64 {
        let mut total = self.loose(moved);
        self.seen_items.iter_mut().for_each(Seen::clear);
        self.changed.items.clear();
        for &i in moved {
            for list in 0..3 {
                let count = [&self.pairs_of, &self.flows_of, &self.planes_of][list][i].len();
                for t in 0..count {
                    let k = [&self.pairs_of, &self.flows_of, &self.planes_of][list][i][t];
                    if self.seen_items[list].first(k) {
                        let cost = match list {
                            0 => self.pair(k),
                            1 => self.rules.copper * self.copper(k),
                            _ => self.rules.plane * self.spread(k),
                        };
                        self.changed.items.push((list, k, cost));
                        total += cost;
                    }
                }
            }
        }
        total
    }

    /// The whole board: mm of connections, crossings, mm² under a current, the bodies.
    pub fn terms(&mut self) -> [f64; 4] {
        let parts: Vec<usize> = (0..self.parts.len()).collect();
        let copper = (0..self.flows.len()).map(|k| self.copper(k)).sum();
        let bodies = self.bodies(&parts);
        let mut found = 0;
        for (k, line) in self.lines.iter().enumerate() {
            for (t, other) in self.lines[..k].iter().enumerate() {
                found += u32::from(self.owner[t] != self.owner[k] && crosses(&line.at, &other.at));
            }
        }
        [self.lengths.iter().sum(), f64::from(found), copper, bodies]
    }
}
