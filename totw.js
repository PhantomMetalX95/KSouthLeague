/* Team of the Week: fans vote for the best seven of each gameweek.
   Uses the same Google sign-in tokens as Fantasy (needs SESSION_SECRET of 16+ characters). */
import crypto from "node:crypto";
import { db } from "./db.js";

const SLOTS = { GK: 1, DEF: 2, MID: 3, FWD: 1 }; /* 1-2-3-1, seven players */
const b64 = (s) => Buffer.from(s).toString("base64url");
const bad = (status, error) => Object.assign(new Error(error), { status });

export async function initTotw() {
  await db.batch(
    [
      `CREATE TABLE IF NOT EXISTS totw_weeks (week INTEGER PRIMARY KEY, open INTEGER NOT NULL DEFAULT 0, updated TEXT)`,
      `CREATE TABLE IF NOT EXISTS totw_votes (week INTEGER NOT NULL, user_id TEXT NOT NULL, picks TEXT NOT NULL, updated TEXT, PRIMARY KEY (week, user_id))`,
    ],
    "write"
  );
}

/* Players who played in a gameweek -> Map(playerId, position). Same week numbering as the website. */
async function pool(week) {
  const fx = (await db.execute("SELECT id, date, week FROM fixtures")).rows;
  const dates = [...new Set(fx.map((f) => f.date))].sort();
  const ids = fx.filter((f) => (f.week > 0 ? +f.week : dates.indexOf(f.date) + 1) === week).map((f) => f.id);
  if (!ids.length) return new Map();
  const rows = (await db.execute({
    sql: `SELECT DISTINCT p.id, p.pos FROM stats s JOIN players p ON p.id = s.player WHERE s.fixture IN (${ids.map(() => "?").join(",")})`,
    args: ids,
  })).rows;
  return new Map(rows.map((r) => [r.id, r.pos]));
}

export function registerTotw(app, { admin, secret }) {
  const enabled = !!(secret && secret.length >= 16);
  const sign = (id, exp) => crypto.createHmac("sha256", secret).update(`fu.${b64(id)}.${exp}`).digest("hex");
  const who = (req) => {
    const [tag, id, exp, sig] = String(req.get("authorization") || "").replace(/^Bearer /, "").split(".");
    if (!enabled || tag !== "fu" || !id || !exp || !sig || +exp < Date.now()) return null;
    const uid = Buffer.from(id, "base64url").toString();
    const want = sign(uid, exp);
    return sig.length === want.length && crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(want)) ? uid : null;
  };
  const wk = (v) => { const n = Number(v); if (!Number.isInteger(n) || n < 1 || n > 200) throw bad(404, "Not found"); return n; };
  const wrap = (fn) => async (req, res, next) => { try { await fn(req, res); } catch (e) { next(e); } };

  /* weeks that have been opened: status, voter count, the signed-in fan's own vote, and the tally once closed */
  app.get("/api/totw", wrap(async (req, res) => {
    const me = who(req), weeks = {};
    for (const r of (await db.execute("SELECT week, open FROM totw_weeks")).rows) weeks[r.week] = { open: !!r.open, voters: 0, tally: {}, mine: null };
    for (const r of (await db.execute("SELECT week, user_id, picks FROM totw_votes")).rows) {
      const w = weeks[r.week];
      if (!w) continue;
      let picks = [];
      try { picks = JSON.parse(r.picks); } catch { /* ignore a damaged row */ }
      w.voters++;
      picks.forEach((id) => { w.tally[id] = (w.tally[id] || 0) + 1; });
      if (me && r.user_id === me) w.mine = picks;
    }
    for (const w of Object.values(weeks)) if (w.open) w.tally = {}; /* hide running totals while voting is open */
    res.set("Cache-Control", "no-store").json({ weeks });
  }));

  app.post("/api/totw/:week/vote", wrap(async (req, res) => {
    if (!enabled) throw bad(503, "Voting isn't switched on yet. The server needs a SESSION_SECRET of 16+ characters.");
    const uid = who(req);
    if (!uid) throw bad(401, "Please sign in with Google again.");
    const n = wk(req.params.week);
    const w = (await db.execute({ sql: "SELECT open FROM totw_weeks WHERE week = ?", args: [n] })).rows[0];
    if (!w) throw bad(404, "Voting hasn't opened for this gameweek.");
    if (!w.open) throw bad(409, "Voting for this gameweek is closed.");
    const picks = req.body?.picks;
    if (!Array.isArray(picks) || picks.length !== 7 || picks.some((p) => typeof p !== "string") || new Set(picks).size !== 7) throw bad(400, "Pick 7 different players.");
    const P = await pool(n), c = { GK: 0, DEF: 0, MID: 0, FWD: 0 };
    for (const id of picks) {
      const pos = P.get(id);
      if (!pos) throw bad(400, "One of those players didn't play in this gameweek.");
      c[pos]++;
    }
    if (Object.keys(SLOTS).some((k) => c[k] !== SLOTS[k])) throw bad(400, "Pick 1 goalkeeper, 2 defenders, 3 midfielders and 1 forward.");
    await db.execute({
      sql: "INSERT INTO totw_votes (week, user_id, picks, updated) VALUES (?, ?, ?, ?) ON CONFLICT(week, user_id) DO UPDATE SET picks = excluded.picks, updated = excluded.updated",
      args: [n, uid, JSON.stringify(picks), new Date().toISOString()],
    });
    res.json({ ok: true });
  }));

  /* admin: open or close voting for a gameweek */
  app.put("/api/totw/:week", admin, wrap(async (req, res) => {
    const n = wk(req.params.week);
    if (typeof req.body?.open !== "boolean") throw bad(400, "open must be true or false");
    if (!(await pool(n)).size) throw bad(400, "There are no match stats for that gameweek yet.");
    await db.execute({
      sql: "INSERT INTO totw_weeks (week, open, updated) VALUES (?, ?, ?) ON CONFLICT(week) DO UPDATE SET open = excluded.open, updated = excluded.updated",
      args: [n, req.body.open ? 1 : 0, new Date().toISOString()],
    });
    res.json({ ok: true });
  }));
}
