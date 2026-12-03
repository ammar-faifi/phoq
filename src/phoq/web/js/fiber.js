// Visual for a Python `Fiber` patch cord: two draggable FC connectors (ports a and b, blue FC/UPC
// or green FC/APC) and a cable that drapes onto the table. Light flow and open-end glow come from
// the server report.
import * as THREE from 'three';
import { TABLE, clamp, connectorColor, wavelengthColor, onATable, tableAt } from './util.js';
import { getGlowTexture, makeFlowTexture } from './textures.js';

const Z = new THREE.Vector3(0, 0, 1);
export const CONN_LEN = 4.0;          // ferrule face → end of strain-relief boot
export const CONN_SEAT = 0.8;         // how far the coupling nut slides over the receptacle
export const REST_Y = 0.6;            // connector axis height when lying on the table (nut radius 0.56)
const CABLE_R = 0.16;
const CABLE_Y = CABLE_R + 0.04;       // cable center line when lying on the breadboard

/**
 * A curve that never dips below `floor`. Catmull-Rom splines overshoot where a cable drops
 * steeply from a connector onto the table; clamping the height keeps it lying on the surface.
 */
export class AboveTable extends THREE.Curve {
  constructor(base, floor) {
    super();
    this.base = base;
    this.floor = floor;
  }
  getPoint(t, out = new THREE.Vector3()) {
    this.base.getPoint(t, out);
    if (out.y < this.floor) out.y = this.floor;
    return out;
  }
}

const onTable = (p, margin = 2) => onATable(p.x, p.z, margin);

// ---- the cable's path ------------------------------------------------------------------------
// Out of each boot the cable runs straight for LEAD (less between boots facing each other close
// up), then follows a path in plan view from one lead to the other while it settles from the
// connector's height onto the table. Ends that face each other along the cord (most cords) take
// their slack as a sideways sag, or as a loop where a sag would bend tighter than BEND_R, as between
// parts close together; other ends get wide turns. Where the cable crosses itself, or a cord laid
// before it, it lies on top.

/** Straight cable out of the boot before it bends or drops. */
const LEAD = 2.6;
/**
 * Room left between the leads of ends that face each other close up, which shorten to leave it:
 * the two legs of the loop cross there instead of running along the other lead.
 */
const CLOSE = 4;
/** Tightest bend of a sag. */
const BEND_R = 4;
/** Deepest sideways sag. */
const SAG_MAX = 22;
/** Shortest run that can sag; ends closer than this take their slack as a loop. */
const SAG_MIN = 6;
/** Radius of the smallest loop. */
const LOOP_MIN = 4.5;
/** Radius of the largest loop, whatever the slack; each cord draws its own a little under it. */
const LOOP_MAX = 10;
/** Slack beyond what a sag can take that makes a loop instead; less is left out of the drawing. */
const LOOP_SLACK = 20;
/** Ends within about 50° of each other face along the cord. */
const FACING = Math.cos(0.9);
/** Most the cable's path may start or end off the line of its connector (25°). */
const TILT = 0.44;
/** Length over which a pass of a crossing rises onto the other one, or dips under it. */
const CROSS_RAMP = 5;
/** Tightest bend of the drop from a connector onto the table. */
const DROP_R = 3;

const ease = (t) => t * t * (3 - 2 * t);
/** A smoothstep that also starts and ends without curvature, so a drop meets the level cable. */
const smoother = (t) => t * t * t * (t * (6 * t - 15) + 10);
const flat = (p) => new THREE.Vector3(p.x, 0, p.z);
/** The horizontal direction of `dir` (along x if it has none). */
const heading = (dir) => {
  const h = new THREE.Vector3(dir.x, 0, dir.z);
  return h.lengthSq() > 1e-9 ? h.normalize() : h.set(1, 0, 0);
};

/** Points P(t) for t = 0 … 1. */
function trace(P, count) {
  const pts = [];
  for (let i = 0; i <= count; i++) pts.push(P(i / count));
  return pts;
}

function pathLength(pts) {
  let s = 0;
  for (let i = 1; i < pts.length; i++) s += pts[i].distanceTo(pts[i - 1]);
  return s;
}

/** About one point per 1.2 cm of a path. */
const pointsFor = (pts) => clamp(Math.round(pathLength(pts) / 1.2), 24, 360);

/** The largest x in [lo, hi] for which length(x), growing with x, stays within target. */
function fit(length, lo, hi, target) {
  if (length(hi) <= target) return hi;
  for (let i = 0; i < 20; i++) {
    const mid = (lo + hi) / 2;
    if (length(mid) <= target) lo = mid;
    else hi = mid;
  }
  return lo;
}

/** A path f(t) → [along, across] in the frame at S with axes w (along the cord) and n. */
const inFrame = (S, w, n, f) => (t) => {
  const [x, y] = f(t);
  return new THREE.Vector3(S.x + w.x * x + n.x * y, 0, S.z + w.z * x + n.z * y);
};

/** Over a run c while shifting across by d: a sideways sag h deep (0 for a straight run). */
const sag = (c, d, h) => (t) => [c * t, h * Math.sin(Math.PI * t) ** 2 + d * ease(t)];

/**
 * Over a run c while shifting across by d: a loop of radius about a, a prolate trochoid over the
 * middle of the run. The cable swings out, comes back across itself and carries on. With c ≤ 0 the
 * far end is level with or behind the near one, and the loop takes the cable around to it.
 */
function loop(c, d, a) {
  // The loop covers the fraction f of the run that keeps its advance per radian at most a/3, and
  // eases into its turn (mu = 1) where it starts from a straight run, so the pace along the run
  // does not jump there; a loop that takes the cable around turns from the start (mu = 0).
  const f = c > 0 ? Math.min(1, (2 * Math.PI * a) / (3 * c)) : 1;
  const mu = c > 0 ? Math.min(1, (3 * c) / (2 * Math.PI * a)) : 0;
  const t1 = (1 - f) / 2;
  return (t) => {
    const tau = clamp((t - t1) / f, 0, 1);
    const phi = Math.PI * (1 + 2 * (tau + mu * (ease(tau) - tau)));
    return [c * t - a * Math.sin(phi), a * (1 + Math.cos(phi)) + d * ease(t)];
  };
}

/**
 * f turned at its ends to leave at slope su and arrive at slope sv (across over along): a cubic
 * that is zero at both ends adds the slopes, since sag and loop start and end parallel to the run.
 * The cubic runs over the length along f, not over t, so it bends f gently all along it, however
 * unevenly f covers its length.
 */
function aim(f, su, sv) {
  const N = 128, xs = [], ys = [], s = [0];
  for (let i = 0; i <= N; i++) {
    const [x, y] = f(i / N);
    if (i) s.push(s[i - 1] + Math.hypot(x - xs[i - 1], y - ys[i - 1]));
    xs.push(x); ys.push(y);
  }
  const L = s[N];
  if (L < 1e-9) return f;
  return (t) => {
    const [x, y] = f(t), k = Math.min(N - 1, Math.floor(t * N));
    const q = (s[k] + (s[k + 1] - s[k]) * (t * N - k)) / L, q2 = q * q, q3 = q2 * q;
    return [x, y + su * L * (q3 - 2 * q2 + q) + sv * L * (q3 - q2)];
  };
}

/** d turned a quarter turn in plan view, the way angles atan2(z, x) grow. */
const quarter = (d) => new THREE.Vector3(-d.z, 0, d.x);

/**
 * The shortest way from S along u to E along v that bends no tighter than r: a turn, a straight
 * and a turn (Dubins' CSC paths), for ends that do not face each other along the cord. Returns
 * the path P(t), t = 0 … 1, and its length.
 */
function turns(S, u, E, v, r) {
  const angle = (p, c) => Math.atan2(p.z - c.z, p.x - c.x);
  // how far round the circle at c from a to b, going round the way s (+1 as angles grow)
  const sweep = (c, a, b, s) => (((s * (angle(b, c) - angle(a, c))) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
  let best = null;
  for (const s1 of [1, -1]) {
    for (const s2 of [1, -1]) {
      // each turn is on a circle beside its end; the straight leaves one circle and meets the other
      const c1 = S.clone().addScaledVector(quarter(u), s1 * r), c2 = E.clone().addScaledVector(quarter(v), s2 * r);
      const d = new THREE.Vector3().subVectors(c2, c1), L = d.length();
      let t;
      if (s1 === s2) {
        if (L < 1e-6) continue;
        t = d.divideScalar(L);
      } else {
        if (L < 2 * r) continue;
        const h = d.divideScalar(L), cos = Math.sqrt(L * L - 4 * r * r) / L, sin = (-2 * s1 * r) / L;
        t = h.clone().multiplyScalar(cos).addScaledVector(quarter(h), -sin);
      }
      const q1 = c1.clone().addScaledVector(quarter(t), -s1 * r), q2 = c2.clone().addScaledVector(quarter(t), -s2 * r);
      const arc1 = r * sweep(c1, S, q1, s1), line = q1.distanceTo(q2), arc2 = r * sweep(c2, q2, E, s2);
      const length = arc1 + line + arc2;
      if (best && best.length <= length) continue;
      const round = (c, p, s, x) => {
        const phi = angle(p, c) + (s * x) / r;
        return new THREE.Vector3(c.x + r * Math.cos(phi), 0, c.z + r * Math.sin(phi));
      };
      best = {
        length,
        at: (f) => {
          const x = f * length;
          if (x <= arc1) return round(c1, S, s1, x);
          if (x <= arc1 + line) return q1.clone().addScaledVector(t, x - arc1);
          return round(c2, q2, s2, x - arc1 - line);
        },
      };
    }
  }
  return best;
}

/** Radius of the circle through a, b and c in plan view. */
function radius(a, b, c) {
  const cr = Math.abs((b.x - a.x) * (c.z - a.z) - (b.z - a.z) * (c.x - a.x));
  if (cr < 1e-12) return Infinity;
  return (Math.hypot(b.x - a.x, b.z - a.z) * Math.hypot(c.x - b.x, c.z - b.z) * Math.hypot(a.x - c.x, a.z - c.z)) / (2 * cr);
}

/** The tightest bend along a path's points, in plan view. */
function tightest(pts) {
  let r = Infinity;
  for (let i = 1; i < pts.length - 1; i++) r = Math.min(r, radius(pts[i - 1], pts[i], pts[i + 1]));
  return r;
}

/** Whether p lies within r of the segment from a to b, in plan view. */
function nearSegment(p, a, b, r) {
  const abx = b.x - a.x, abz = b.z - a.z, l2 = abx * abx + abz * abz;
  const t = l2 > 0 ? clamp(((p.x - a.x) * abx + (p.z - a.z) * abz) / l2, 0, 1) : 0;
  const dx = p.x - a.x - t * abx, dz = p.z - a.z - t * abz;
  return dx * dx + dz * dz < r * r;
}

/**
 * The cable's path in plan view (y = 0) from S, leaving along u, to E, arriving along v, using
 * about `budget` of cable. The slack drapes toward the front of the table, or toward `side` (±1
 * along x) for a cord that runs front to back, and to the other side or smaller when it would
 * leave the table.
 */
function planPath(S, u, E, v, budget, side, loopMax) {
  const leaves = (pts) => pts.some((p) => !onTable(p) && !nearSegment(p, S, E, 1.5));
  // Ends that do not face each other: turns as wide as the slack allows, up to loopMax, and
  // tighter where they would leave the table.
  const around = () => {
    const way = (r) => turns(S, u, E, v, r);
    if (!way(LOOP_MIN)) return [S.clone(), E.clone()];
    const r = fit((x) => way(x).length, LOOP_MIN, Math.max(loopMax, LOOP_MIN), budget);
    for (const x of [r, (r + LOOP_MIN) / 2, LOOP_MIN]) {
      const pts = trace(way(x).at, 48);
      if (!leaves(pts) || x === LOOP_MIN) return trace(way(x).at, pointsFor(pts));
    }
  };
  const D = new THREE.Vector3().subVectors(E, S);
  const w = new THREE.Vector3().addVectors(u, v);
  if (u.dot(v) < FACING || w.lengthSq() < 1e-6) return around();
  w.normalize();
  if (D.dot(w) > 1) {
    // Turn the frame toward the far end as far as both ends stay within TILT of it, so that a
    // sideways offset between the ends does not skew the loop.
    const beta = Math.atan2(w.x * D.z - w.z * D.x, w.dot(D));
    const turn = Math.sign(beta) * Math.min(Math.abs(beta), Math.max(0, TILT - Math.acos(Math.min(1, u.dot(w)))));
    const cos = Math.cos(turn), sin = Math.sin(turn);
    w.set(w.x * cos - w.z * sin, 0, w.x * sin + w.z * cos);
  }
  const c = D.dot(w);
  const n = new THREE.Vector3(-w.z, 0, w.x);
  if (Math.abs(D.dot(n)) > Math.max(c, 0) + 8) return around();
  if (Math.abs(n.z) > 0.2 ? n.z < 0 : n.x * side < 0) n.negate();

  // The shape on each side: make(size) at the size that uses the budget, and the smallest size;
  // none where every shape on that side would bend tighter than BEND_R (an offset too large).
  const plans = [n, n.clone().negate()].map((nn) => {
    const d = D.dot(nn), su = u.dot(nn) / u.dot(w), sv = v.dot(nn) / v.dot(w);
    const sagged = (x) => aim(sag(c, d, x), su, sv), looped = (x) => aim(loop(c, d, x), su, sv);
    const path = (f, count) => trace(inFrame(S, w, nn, f), count);
    const length = (f) => pathLength(path(f, 48));
    const smooth = (f) => tightest(path(f, 120)) >= BEND_R;
    if (c > 1) {
      // A sag, or a straight run, while the slack is too little for a loop.
      const hMax = Math.min(SAG_MAX, (c * c) / (2 * Math.PI ** 2 * BEND_R));
      let h = c >= SAG_MIN ? fit((x) => length(sagged(x)), 0, hMax, budget) : 0;
      while (h > 0.5 && !smooth(sagged(h))) h *= 0.7;
      if (h <= 0.5) h = 0;
      if (budget - length(sagged(h)) < LOOP_SLACK && smooth(sagged(h))) return { nn, make: sagged, size: h, min: 0 };
    }
    let aMin = Math.max(LOOP_MIN, (-2.5 * c) / (2 * Math.PI));
    while (aMin < 2 * LOOP_MAX && !smooth(looped(aMin))) aMin += 0.5;
    if (!smooth(looped(aMin))) return null;
    return { nn, make: looped, size: fit((x) => length(looped(x)), aMin, Math.max(loopMax, aMin), budget), min: aMin };
  }).filter(Boolean);
  if (!plans.length) return around();
  for (const scale of [1, 0.8, 0.6, 0.4]) {
    for (const p of plans) {
      const P = inFrame(S, w, p.nn, p.make(Math.max(p.size * scale, p.min)));
      const pts = trace(P, 48);
      if (!leaves(pts)) return trace(P, pointsFor(pts));
    }
  }
  const { nn, make, min } = plans[0];
  const P = inFrame(S, w, nn, make(min));
  return trace(P, pointsFor(trace(P, 48)));
}

/** Where segments a–b and c–d cross in plan view: their fractions along each, or null. */
function crossing(a, b, c, d) {
  const rx = b.x - a.x, rz = b.z - a.z, sx = d.x - c.x, sz = d.z - c.z;
  const den = rx * sz - rz * sx;
  if (Math.abs(den) < 1e-9) return null;
  const qx = c.x - a.x, qz = c.z - a.z;
  const t = (qx * sz - qz * sx) / den, s = (qx * rz - qz * rx) / den;
  return t >= 0 && t < 1 && s >= 0 && s < 1 ? [t, s] : null;
}

/**
 * How far apart in height two passes crossing in plan view must be to clear each other: a cable's
 * thickness, more where they slope (a–b and p–q, each with heights) and cross at a shallow angle.
 */
function clearance(a, b, p, q) {
  const la = Math.hypot(b.x - a.x, b.z - a.z), lp = Math.hypot(q.x - p.x, q.z - p.z);
  const u = [(b.x - a.x) / la, (b.y - a.y) / la, (b.z - a.z) / la];
  const v = [(q.x - p.x) / lp, (q.y - p.y) / lp, (q.z - p.z) / lp];
  const n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
  const sin = Math.abs(n[1]);   // sine of the crossing angle in plan view
  return (2 * CABLE_R + 0.06) * Math.min(3, Math.hypot(...n) / Math.max(sin, 1e-3));
}

/** Arc length in plan view from the first point to each. */
function planArc(pts) {
  const s = [0];
  for (let i = 1; i < pts.length; i++) s.push(s[i - 1] + Math.hypot(pts[i].x - pts[i - 1].x, pts[i].z - pts[i - 1].z));
  return s;
}

/** Heights along a plan path: level out of each connector (yA, yB), settling onto the table. */
function settle(pts, yA, yB) {
  const s = planArc(pts), total = s[s.length - 1];
  const hA = Math.max(yA - CABLE_Y, 0), hB = Math.max(yB - CABLE_Y, 0);
  // A drop of h over d bends at radius about d²/6h: at least DROP_R.
  const drop = (h) => clamp(Math.max(3 * h, Math.sqrt(6 * h * DROP_R)), 2, 30);
  const dA = drop(hA), dB = drop(hB), H = Math.max(hA, hB, 1e-6);
  pts.forEach((p, i) => {
    const a = hA * (1 - smoother(Math.min(s[i] / dA, 1)));
    const b = hB * (1 - smoother(Math.min((total - s[i]) / dB, 1)));
    // Either drop alone where only one reaches; where both do (a short cord), a smooth sag between
    // them that stays below the higher connector.
    p.y = CABLE_Y + a + b - (a * b) / H;
  });
  return pts;
}

/**
 * Where the cable `pts` (plan arc lengths s) crosses itself too close in height to clear, and the
 * height the later pass must be at there to lie on the earlier one: [arc length, height]. A later
 * pass already well under the earlier one (on the table under a cable still dropping from its
 * connector) stays there.
 */
function crossings(pts, s) {
  const out = [];
  for (let j = 2; j < pts.length - 1; j++) {
    const p = pts[j], q = pts[j + 1];
    for (let i = 0; i < j - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      if (Math.max(a.x, b.x) < Math.min(p.x, q.x) || Math.min(a.x, b.x) > Math.max(p.x, q.x)) continue;
      const hit = crossing(a, b, p, q);
      if (!hit) continue;
      const earlier = a.y + (b.y - a.y) * hit[0], later = p.y + (q.y - p.y) * hit[1];
      const need = clearance(a, b, p, q);
      if (Math.abs(later - earlier) < need) out.push([s[j] + (s[j + 1] - s[j]) * hit[1], earlier + need]);
    }
  }
  return out;
}

/** Height between the center lines of two cables lying one on the other. */
const STACK = 2 * CABLE_R + 0.08;

/** Closest approach in plan view of segments p–q and a–b: [fraction along p–q, along a–b, distance]. */
function planClosest(p, q, a, b) {
  const hit = crossing(a, b, p, q);
  if (hit) return [hit[1], hit[0], 0];
  const onto = (x, c, d) => {
    const cx = d.x - c.x, cz = d.z - c.z, l2 = cx * cx + cz * cz;
    return l2 > 0 ? clamp(((x.x - c.x) * cx + (x.z - c.z) * cz) / l2, 0, 1) : 0;
  };
  let best = null;
  for (const [t, u] of [[0, onto(p, a, b)], [1, onto(q, a, b)], [onto(a, p, q), 0], [onto(b, p, q), 1]]) {
    const h = Math.hypot(p.x + (q.x - p.x) * t - a.x - (b.x - a.x) * u, p.z + (q.z - p.z) * t - a.z - (b.z - a.z) * u);
    if (!best || h < best[2]) best = [t, u, h];
  }
  return best;
}

/**
 * Where the cable `pts` (plan arc lengths s) touches `other`, a cord laid before it, and the
 * height it must be at there to lie on top: [arc length, height] wherever the two come closer
 * than STACK in plan view, whether they cross or run side by side.
 */
function contacts(pts, s, other) {
  const out = [];
  for (let j = 0; j < pts.length - 1; j++) {
    const p = pts[j], q = pts[j + 1];
    const x0 = Math.min(p.x, q.x) - STACK, x1 = Math.max(p.x, q.x) + STACK;
    const z0 = Math.min(p.z, q.z) - STACK, z1 = Math.max(p.z, q.z) + STACK;
    for (let i = 0; i < other.length - 1; i++) {
      const a = other[i], b = other[i + 1];
      if (Math.max(a.x, b.x) < x0 || Math.min(a.x, b.x) > x1 || Math.max(a.z, b.z) < z0 || Math.min(a.z, b.z) > z1) continue;
      const [t, u, h] = planClosest(p, q, a, b);
      if (h >= STACK) continue;
      // stacked further apart where either slopes, as off a connector, to clear it square to the slope
      const slope = Math.max(Math.abs(b.y - a.y) / (Math.hypot(b.x - a.x, b.z - a.z) + 1e-6), Math.abs(q.y - p.y) / (Math.hypot(q.x - p.x, q.z - p.z) + 1e-6));
      out.push([s[j] + (s[j + 1] - s[j]) * t, a.y + (b.y - a.y) * u + Math.sqrt((STACK * STACK - h * h) * (1 + slope * slope))]);
    }
  }
  return out;
}

/** Half the length of a bump `rise` high that bends no tighter than DROP_R, and at least CROSS_RAMP. */
const ramp = (rise) => Math.max(CROSS_RAMP, Math.PI * Math.sqrt((Math.abs(rise) * DROP_R) / 2));

/**
 * Lay pts over what it touches: each [at, height] of `floors` is a bump that rises off the table
 * to that height and back down, and the cable keeps its own height wherever that is higher.
 * Returns whether it raised any point.
 */
function layOver(pts, s, floors) {
  let raised = false;
  for (const [at, height] of floors) {
    const rise = height - CABLE_Y, half = ramp(rise);
    pts.forEach((p, k) => {
      const x = Math.abs(s[k] - at) / half, y = CABLE_Y + rise * Math.cos((x * Math.PI) / 2) ** 2;
      if (x < 1 && y > p.y) { p.y = y; raised = true; }
    });
  }
  return raised;
}

/**
 * Round off where the cable bends upward too tightly: at the foot of a drop from a connector, and in
 * the dips `layOver` leaves between two bumps or where a bump comes down onto a drop. Raises pts
 * (plan arc lengths s) to the lowest heights over them that bend upward no tighter than 2·DROP_R, as
 * the spline drawn through a bend at one point bends about twice as tight as the points. Points only
 * ever go up, and where the cable already bends that gently it stays as it is.
 */
function fillDips(pts, s) {
  // y bends upward no tighter than r exactly where y − s²/2r is concave: lift that to its upper hull
  const r = 2 * DROP_R, g = (k) => pts[k].y - (s[k] * s[k]) / (2 * r), hull = [];
  for (let k = 0; k < pts.length; k++) {
    while (hull.length > 1) {
      const i = hull[hull.length - 2], j = hull[hull.length - 1];
      if ((g(j) - g(i)) * (s[k] - s[i]) > (g(k) - g(i)) * (s[j] - s[i])) break;   // j above i–k
      hull.pop();
    }
    hull.push(k);
  }
  for (let h = 1; h < hull.length; h++) {
    const i = hull[h - 1], j = hull[h], gi = g(i), gj = g(j);
    if (s[j] - s[i] < 1e-9) continue;
    for (let k = i + 1; k < j; k++) pts[k].y = gi + ((gj - gi) * (s[k] - s[i])) / (s[j] - s[i]) + (s[k] * s[k]) / (2 * r);
  }
}

/** The extent of points in plan view, [xMin, zMin, xMax, zMax]. */
function boxOf(pts) {
  const box = [Infinity, Infinity, -Infinity, -Infinity];
  for (const p of pts) {
    box[0] = Math.min(box[0], p.x); box[1] = Math.min(box[1], p.z);
    box[2] = Math.max(box[2], p.x); box[3] = Math.max(box[3], p.z);
  }
  return box;
}

/** Whether two plan extents overlap, or come within a cable's thickness. */
const overlaps = (a, b) => a[0] <= b[2] + 1 && b[0] <= a[2] + 1 && a[1] <= b[3] + 1 && b[1] <= a[3] + 1;

const connGeo = {
  nut: new THREE.CylinderGeometry(0.56, 0.56, 1.0, 18),
  body: new THREE.CylinderGeometry(0.42, 0.42, 1.25, 16),
  key: new THREE.BoxGeometry(0.22, 0.25, 0.7),
  boot: new THREE.CylinderGeometry(0.2, 0.36, 1.75, 14),
  hit: new THREE.CylinderGeometry(1.1, 1.1, CONN_LEN + 0.6, 10),
};
const connMat = {
  nut: new THREE.MeshStandardMaterial({ color: 0xc7ced9, metalness: 1, roughness: 0.25 }),
  body: new THREE.MeshStandardMaterial({ color: 0x2563eb, metalness: 0.1, roughness: 0.4 }),
  boot: new THREE.MeshStandardMaterial({ color: 0xe5be1c, metalness: 0, roughness: 0.55 }),
  hit: new THREE.MeshBasicMaterial({ visible: false }),
};

export class FiberEnd {
  constructor(fiber, index) {
    this.fiber = fiber;
    this.index = index;
    this.portName = index ? 'b' : 'a';     // the Python port of the cord
    this.attached = null;                  // { part, port } when plugged in
    this.emit = 0;
    this.emitLambda = 1550e-9;
    this.dir = new THREE.Vector3(1, 0, 0);

    this.connector = 'FC/UPC';
    this.bodyMat = connMat.body.clone();   // colored by connector type
    this.bootMat = connMat.boot.clone();
    const g = new THREE.Group();
    const along = (mesh, z) => { mesh.rotation.x = Math.PI / 2; mesh.position.z = z; mesh.castShadow = true; g.add(mesh); return mesh; };
    along(new THREE.Mesh(connGeo.nut, connMat.nut), 0.5);
    along(new THREE.Mesh(connGeo.body, this.bodyMat), 1.6);
    const key = new THREE.Mesh(connGeo.key, this.bodyMat);
    key.position.set(0, 0.48, 1.4);
    g.add(key);
    along(new THREE.Mesh(connGeo.boot, this.bootMat), 3.1);
    along(new THREE.Mesh(connGeo.hit, connMat.hit), CONN_LEN / 2 - 0.2);
    g.traverse((o) => { o.userData.fiberEnd = this; });
    this.group = g;

    this.glow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: getGlowTexture(), color: 0xff3fb4, transparent: true, depthWrite: false,
      blending: THREE.AdditiveBlending, toneMapped: false,
    }));
    this.glow.visible = false;
    this.glow.raycast = () => {};
    g.add(this.glow);
  }

  /** Connector housing and boot in the type's color: FC/UPC blue, FC/APC green. */
  setConnector(type) {
    this.connector = type ?? 'FC/UPC';
    const c = connectorColor(this.connector);
    this.bodyMat.color.setHex(c);
    this.bootMat.color.setHex(c).multiplyScalar(1.25);
  }

  get other() { return this.fiber.ends[1 - this.index]; }
  get path() { return `${this.fiber.name}.${this.portName}`; }
  get position() { return this.group.position; }

  orient(dir) {
    this.dir.copy(dir).normalize();
    this.group.quaternion.setFromUnitVectors(Z, this.dir);
  }
  faceAwayFrom(target) {
    const d = new THREE.Vector3().subVectors(target, this.position).setY(0);
    if (d.lengthSq() < 1e-6) d.set(1, 0, 0);
    this.orient(d.normalize());
  }
  /** Ferrule seated in a component's receptacle. */
  seat(part, portName) {
    const pos = new THREE.Vector3(), dir = new THREE.Vector3();
    if (!part.portWorld(portName, pos, dir)) return;
    this.group.position.copy(pos).addScaledVector(dir, -CONN_SEAT);
    this.orient(dir);
  }
  cableStart(out) { return out.copy(this.dir).multiplyScalar(CONN_LEN).add(this.position); }
}

export class FiberVisual {
  constructor(lab, comp) {
    this.lab = lab;
    this.name = comp.name;
    this.type = 'Fiber';
    this.length = comp.params.length;
    this.ends = [new FiberEnd(this, 0), new FiberEnd(this, 1)];
    this.setConnectors(comp);
    this.flowTex = makeFlowTexture();
    this.material = new THREE.MeshStandardMaterial({
      color: 0xe8c21a, roughness: 0.5, metalness: 0.0,
      emissive: 0x000000, emissiveMap: this.flowTex, emissiveIntensity: 1,
    });
    this.mesh = new THREE.Mesh(new THREE.BufferGeometry(), this.material);
    this.mesh.castShadow = true;
    this.mesh.userData.fiber = this;
    this.bow = Math.random() < 0.5 ? 1 : -1;
    /** Radius of this cord's largest loop: a little under LOOP_MAX, so parallel cords' loops differ. */
    this.loopMax = LOOP_MAX * (0.8 + 0.2 * Math.random());
    /** The cable from boot to boot with its own heights, before it is laid over other cords. */
    this.own = null;
    /** The cable as drawn: lifted where it crosses itself or a cord laid before it. */
    this.drawn = null;
    /** The cable's extent in plan view, [xMin, zMin, xMax, zMax]. */
    this.box = null;
    /** Whether the drawn cable is out of date: it moved, or a cord it lies on did. */
    this.dirty = false;
    this.flow = { fwd: 0, bwd: 0, wavelength: 1550e-9 };
    this.key = '';
    lab.scene.add(this.mesh, this.ends[0].group, this.ends[1].group);
    const x0 = tableAt(lab.controls.target.x).x;             // a new cord lies on the table in view
    this.ends.forEach((e, i) => this.rest(e, x0 - 10 + i * 20, TABLE.depth / 2 - 9));
  }

  get group() { return this.mesh; }
  get reach() { return Math.min(this.length * 100, 400) - 2 * CONN_LEN - 6; }

  refresh(comp) { this.length = comp.params.length; this.key = ''; this.setConnectors(comp); }

  setConnectors(comp) {
    this.ends[0].setConnector(comp.params.connector_a);
    this.ends[1].setConnector(comp.params.connector_b);
  }

  rest(end, x, z, faceTarget) {
    end.group.position.set(x, REST_Y, z);
    end.faceAwayFrom(faceTarget ?? end.other.position);
  }

  /** Keep a free end within reach of the other one (dragging pulls the slack along). */
  pull(moved) {
    const other = moved.other;
    if (other.attached) return;
    const d = new THREE.Vector3().subVectors(other.position, moved.position).setY(0);
    if (d.length() <= this.reach) return;
    d.setLength(this.reach);
    other.group.position.set(moved.position.x + d.x, REST_Y, moved.position.z + d.z);
    other.faceAwayFrom(moved.position);
  }

  /** Lay the cable out between its connectors; the cords laid after it that cross it redraw. */
  rebuild() {
    const [A, B] = this.ends;
    const pA = A.cableStart(new THREE.Vector3()), pB = B.cableStart(new THREE.Vector3());
    const u = heading(A.dir), v = heading(B.dir).negate(), D = flat(pB).sub(flat(pA)), along = D.dot(u);
    // Boots facing each other on about one line, closer than two leads and CLOSE: the leads shorten
    // to leave CLOSE between them, and the loop stays small enough to be 0.9 off the line, clear of
    // the other connector, where it passes that boot (it leaves the line as x²/2a).
    const close = u.dot(v) >= FACING && along > 0 && D.addScaledVector(u, -along).length() < 3;
    const lead = close ? clamp((along - CLOSE) / 2, 0.5, LEAD) : LEAD;
    const loopMax = close ? Math.min(this.loopMax, Math.max(LOOP_MIN, (along - lead) ** 2 / 1.8)) : this.loopMax;
    const a1 = pA.clone().addScaledVector(A.dir, lead), b1 = pB.clone().addScaledVector(B.dir, lead);
    const budget = Math.max(Math.min(this.length * 100, 400) - 2 * (CONN_LEN + lead + 1), 10);
    const plan = planPath(flat(a1), u, flat(b1), v, budget, this.bow, loopMax);
    const old = this.box;
    // the leads in two, so the spline through the points bends evenly where a lead meets the path
    const half = (p, q) => p.clone().lerp(q, 0.5);
    this.own = [pA, half(pA, a1), ...settle(plan, a1.y, b1.y), half(b1, pB), pB];
    this.box = boxOf(this.own);
    this.dirty = true;
    if (old) this.settleLater(old);   // cords that lay on it where it was; draw() does where it is
  }

  /** Have the cords laid after this one redraw where they may lie on it: within `box`. */
  settleLater(box) {
    let later = false;
    for (const f of this.lab.fibers.values()) {
      if (f === this) later = true;
      else if (later && f.box && overlaps(f.box, box)) f.dirty = true;
    }
  }

  /**
   * Draw the cable: where it crosses itself the later pass goes over, and where it touches a cord
   * laid before it (earlier in the lab) it lies on top. Further rounds settle lifts close enough
   * together that one disturbs another.
   */
  draw() {
    this.dirty = false;
    const pts = this.own.map((p) => p.clone()), s = planArc(pts), under = [];
    for (const f of this.lab.fibers.values()) {
      if (f === this) break;
      if (f.drawn && overlaps(f.box, this.box)) under.push(f.drawn);
    }
    // Each round rounds off the dips (at first only where the cable lands from a connector) and lays
    // the cable over what it crosses or touches, ending on that, so it stays clear where rounding
    // off lifted a pass it lies on.
    const floors = () => [...crossings(pts, s), ...under.flatMap((o) => contacts(pts, s, o))];
    for (let round = 0; round < 4; round++) {
      fillDips(pts, s);
      if (!layOver(pts, s, floors())) break;
    }
    const moved = !this.drawn || this.drawn.length !== pts.length || pts.some((p, k) => p.distanceToSquared(this.drawn[k]) > 1e-10);
    this.drawn = pts;
    if (moved) this.settleLater(this.box);
    const curve = new AboveTable(new THREE.CatmullRomCurve3(pts, false, 'centripetal'), CABLE_Y);
    curve.arcLengthDivisions = Math.max(200, 2 * pts.length);
    const arc = curve.getLength();
    this.mesh.geometry.dispose();
    this.mesh.geometry = new THREE.TubeGeometry(curve, Math.min(260, Math.max(80, Math.round(arc * 1.2))), CABLE_R, 8, false);
    this.flowTex.repeat.set(Math.max(1, arc / 7), 1);
  }

  update(dt, showFlow) {
    for (const e of this.ends) if (e.attached) e.seat(e.attached.part, e.attached.port);
    const key = this.ends.map((e) => `${e.position.x.toFixed(2)},${e.position.y.toFixed(2)},${e.position.z.toFixed(2)},${e.dir.x.toFixed(3)},${e.dir.z.toFixed(3)}`).join('|') + this.length;
    if (key !== this.key) { this.key = key; this.rebuild(); }
    if (this.dirty) this.draw();

    const P = this.flow.fwd + this.flow.bwd;
    if (showFlow && P > 1e-12) {
      const level = Math.min(1, Math.max(0.15, (Math.log10(P) + 10) / 8));   // 100 pW → dim, 10 mW → full
      this.material.color.setHex(0x6e5c10);      // darker jacket so the light color reads
      this.material.emissive.setHex(wavelengthColor(this.flow.wavelength).hex);
      this.material.emissiveIntensity = 0.25 + 0.9 * level;
      this.flowTex.offset.x -= (this.flow.fwd >= this.flow.bwd ? 1 : -1) * dt * 1.6;
    } else {
      this.material.color.setHex(0xe8c21a);
      this.material.emissive.setHex(0x000000);
    }
    for (const e of this.ends) {
      const lit = !e.attached && e.emit > 1e-12;
      e.glow.visible = lit;
      if (lit) {
        const s = 2.2 + 2.5 * Math.min(1, Math.max(0, (Math.log10(e.emit) + 8) / 6));
        e.glow.scale.set(s, s, 1);
        e.glow.position.set(0, 0, -0.25);
        e.glow.material.color.setHex(wavelengthColor(e.emitLambda).hex);
      }
    }
  }

  dispose() {
    for (const f of this.lab.fibers.values()) if (f !== this) f.dirty = true;   // cords on it settle back
    this.mesh.removeFromParent();
    this.mesh.geometry.dispose();
    this.material.dispose();
    this.flowTex.dispose();
    for (const e of this.ends) { e.group.removeFromParent(); e.glow.material.dispose(); e.bodyMat.dispose(); e.bootMat.dispose(); }
  }
}
