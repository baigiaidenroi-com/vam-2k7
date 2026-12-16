/**
 * =========================================================================
 * FILE: api/ai-proxy.js | VAM CLOUD PRO v4.4 (BLD-20261216-VAM-V4.4)
 * MO TA: Vercel Serverless Zero-Urlfetch AI Gateway (0d, 60s timeout):
 *   - ZERO hardcoded URL / ZERO hardcoded Secret (doc tu process.env Vercel)
 *   - Tu dong do Model song tu AI Studio + xep hang S+ -> S -> A -> B
 *   - 18s Workhorse Reserve + Fast-Skip 429-RPD / 503 + Groq fallback
 *   - Ho tro: health | discover_models | generate_10blocks | wake_worker | gemini_raw
 * =========================================================================
 */
const POOL = { keys: [], groqKey: '', groqKeys: [], ghRepo: '', loadedAt: 0 };
const COOLDOWN = new Map();
const DEAD_KEYS = new Set();
const DEAD_MODS = new Map();
const DISC = { loadedAt: 0, all: [], elite: [], lite: [], gemma: [] };
let RR = 0;

async function postGas(gasUrl, payload, ms) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), ms || 22000);
  try {
    const r = await fetch(gasUrl, {
      method: 'POST', headers: { 'Content-Type': 'text/plain;charset=utf-8' },
      body: JSON.stringify(payload), redirect: 'follow', signal: ctrl.signal
    });
    const txt = await r.text();
    try { return JSON.parse(txt); } catch (e) { return { status: 'error', message: 'GAS non-JSON' }; }
  } finally { clearTimeout(t); }
}

async function ensurePool(gasUrl, syncSecret, force) {
  if (!force && POOL.keys.length && (Date.now() - POOL.loadedAt < 900000)) return true;
  if (!gasUrl || !syncSecret) return POOL.keys.length > 0;
  const r = await postGas(gasUrl, { mode: 'nightWorker', cmd: 'fetchPool', syncSecret: syncSecret }, 20000);
  if (r && r.status === 'ok' && Array.isArray(r.geminiKeys) && r.geminiKeys.length) {
    POOL.keys = r.geminiKeys.map((k) => String(k || '').trim()).filter(Boolean);
    POOL.groqKeys = Array.isArray(r.groqKeys) ? r.groqKeys.filter(Boolean) : []; POOL.groqKey = String(r.groqKey || POOL.groqKeys[0] || process.env.GROQ_API_KEY || '').trim(); if (POOL.groqKey && POOL.groqKeys.indexOf(POOL.groqKey) === -1) POOL.groqKeys.unshift(POOL.groqKey);
    POOL.ghRepo = String(r.ghRepo || process.env.VAM_GH_REPO || 'baigiaidenroi-com/vam-2k7').trim();
    POOL.loadedAt = Date.now();
    return true;
  }
  return POOL.keys.length > 0;
}

async function discoverModels(force) {
  if (!force && DISC.all.length && (Date.now() - DISC.loadedAt < 21600000)) return DISC;
  const pk = POOL.keys.find((k) => k && !k.startsWith('AQ.')) || POOL.keys[0] || '';
  const found = [];
  if (pk) {
    const ctrl = new AbortController(), t = setTimeout(() => ctrl.abort(), 8000);
    try {
      const r = await fetch('https://generativelanguage.googleapis.com/v1beta/models?pageSize=100&key=' + encodeURIComponent(pk), { signal: ctrl.signal });
      clearTimeout(t);
      if (r.ok) {
        const d = await r.json();
        (d.models || []).forEach((m) => {
          if ((m.supportedGenerationMethods || []).indexOf('generateContent') === -1) return;
          const s = String(m.name || '').replace(/^models\//i, '').trim();
          if (!s || /tts|image|imagen|veo|lyria|embedding|aqa|bison|gecko|live|audio|latest$|gemini-1\.|gemini-2\.0-|2\.5-pro|3\.1-pro/i.test(s)) return;
          if (found.indexOf(s) === -1) found.push(s);
        });
      }
    } catch (e) { clearTimeout(t); }
  }
  const list = found.length ? found : ['gemini-4-hydrogen', 'gemini-3.8-flash', 'gemini-3.6-flash', 'gemini-3-flash-preview', 'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite', 'gemma-4-31b-it'];
  DISC.elite = list.filter((s) => /hydrogen|3\.8-flash|3\.6-flash|3-flash|2\.5-flash$/i.test(s) && !/lite/i.test(s));
  DISC.lite = list.filter((s) => /flash-lite/i.test(s));
  DISC.gemma = list.filter((s) => /^gemma-/i.test(s));
  DISC.all = list; DISC.loadedAt = Date.now();
  return DISC;
}

async function generateSmart(prompt, opts) {
  const o = opts || {};
  await discoverModels(false);
  const E = DISC.elite.length ? DISC.elite : ['gemini-4-hydrogen', 'gemini-3.8-flash', 'gemini-3-flash-preview'];
  const L = DISC.lite.length ? DISC.lite : ['gemini-3.5-flash-lite', 'gemini-3.1-flash-lite'];
  const G = DISC.gemma.length ? DISC.gemma : ['gemma-4-31b-it'];
  let ladder = [].concat(E, L, G).filter((v, i, a) => v && a.indexOf(v) === i);
  if (o.model && o.model !== 'AUTO') ladder = [o.model].concat(ladder.filter((x) => x !== o.model));
  if (o.jsonMode) ladder = ladder.filter((m) => !m.startsWith('gemma-'));

  const deadline = Date.now() + Number(o.budgetMs || 48000);
  const n = POOL.keys.length;
  let lastErr = 'Hết hạn mức dàn Key';

  for (let mi = 0; mi < ladder.length; mi++) {
    const mod = ladder[mi], isGemma = mod.startsWith('gemma-'), isElite = !isGemma && !/lite/i.test(mod);
    if ((DEAD_MODS.get(mod) || 0) > Date.now()) continue;
    const hasWorkhorseAhead = ladder.slice(mi + 1).some((m) => /lite|^gemma-/i.test(m));
    if (isElite && hasWorkhorseAhead && (deadline - Date.now()) < 18000) continue;
    if (Date.now() > deadline) break;

    const start = (RR++) % Math.max(1, n), wave = [];
    for (let off = 0; off < n && wave.length < 4; off++) {
      const idx = (start + off) % n;
      if (DEAD_KEYS.has(idx) || (COOLDOWN.get(idx + '::' + mod) || 0) > Date.now()) continue;
      wave.push(idx);
    }
    if (!wave.length) continue;

    const body = {
      contents: [{ role: 'user', parts: [{ text: isGemma ? String(prompt).slice(0, 17500) : String(prompt) }] }],
      generationConfig: { temperature: o.temperature !== undefined ? Number(o.temperature) : 0.3, maxOutputTokens: isGemma ? 4096 : Number(o.maxTokens || 8192) }
    };
    if (o.jsonMode && !isGemma) body.generationConfig.responseMimeType = 'application/json';

    const results = await Promise.all(wave.map(async function (ki) {
      const ctrl = new AbortController(), t = setTimeout(() => ctrl.abort(), Math.min(26000, Math.max(6000, deadline - Date.now())));
      try {
        const r = await fetch('https://generativelanguage.googleapis.com/v1beta/models/' + encodeURIComponent(mod) + ':generateContent?key=' + encodeURIComponent(POOL.keys[ki]), {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: ctrl.signal
        });
        clearTimeout(t);
        const raw = await r.text();
        if (r.status === 200) {
          const j = JSON.parse(raw), pts = (j.candidates && j.candidates[0] && j.candidates[0].content && j.candidates[0].content.parts) || [];
          const txt = pts.filter((p) => p && !p.thought && p.text).map((p) => p.text).join('').trim();
          if (txt) return { ok: true, text: txt, model: mod, keyIndex: ki + 1 };
        }
        if (r.status === 429) COOLDOWN.set(ki + '::' + mod, Date.now() + (/per[_\s-]?day|daily|limit:\s*0/i.test(raw) ? 720000 : 65000));
        else if (r.status === 401 || r.status === 403) { if (/invalid|expired|suspended/i.test(raw)) DEAD_KEYS.add(ki); }
        else if (r.status === 404) DEAD_MODS.set(mod, Date.now() + 1800000);
        else if (r.status === 503) DEAD_MODS.set(mod, Date.now() + 120000);
        return { ok: false, code: r.status, err: mod + ' HTTP ' + r.status };
      } catch (e) { clearTimeout(t); return { ok: false, code: 0, err: mod + ' Timeout' }; }
    }));
    const win = results.find((x) => x && x.ok);
    if (win) return win;
    const firstFail = results.find((x) => x && x.err);
    if (firstFail) lastErr = firstFail.err;
  }

  // Emergency Groq fallback if all Gemini keys hit 429
  if (POOL.groqKey && !o.jsonMode) {
    try {
      const rG = await fetch('https://api.groq.com/openai/v1/chat/completions', {
        method: 'POST', headers: { Authorization: 'Bearer ' + POOL.groqKey, 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: 'llama-3.3-70b-versatile', messages: [{ role: 'user', content: String(prompt).slice(0, 24000) }], temperature: 0.3, max_tokens: 6144 })
      });
      if (rG.ok) {
        const dG = await rG.json(), txt = (((dG.choices || [])[0] || {}).message || {}).content || '';
        if (txt.trim()) return { ok: true, text: txt.trim(), model: 'groq/llama-3.3-70b-versatile', keyIndex: 0 };
      }
    } catch (eG) {}
  }
  return { ok: false, message: lastErr };
}

module.exports = async function (req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'POST, GET, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type');
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method === 'GET') return res.status(200).json({ status: 'ok', service: 'VAM Cloud Pro v4.4 Vercel Zero-Urlfetch Gateway', cachedKeys: POOL.keys.length });

  let body = req.body;
  if (typeof body === 'string') { try { body = JSON.parse(body); } catch (e) { body = {}; } }
  body = body || {};

  const gasUrl = String(process.env.VAM_GAS_EXEC_URL || body.gasUrl || '').trim();
  const syncSecret = String(process.env.VAM_SYNC_SECRET || body.syncSecret || '').trim();
  const mode = String(body.mode || 'gemini_raw').toLowerCase();

  try {
    if (!gasUrl || !syncSecret) return res.status(200).json({ status: 'error', message: 'Thiếu biến môi trường VAM_GAS_EXEC_URL / VAM_SYNC_SECRET trên Vercel!' });
    const loaded = await ensurePool(gasUrl, syncSecret, !!body.forceReload);
    if (mode === 'health') return res.status(200).json({ status: 'ok', keyCount: POOL.keys.length, hasGroq: !!POOL.groqKey, runtime: 'vam-vercel-v4.4' });
    if (mode === 'discover_models') { const d = await discoverModels(!!body.force); return res.status(200).json({ status: 'ok', discovered: d, keyCount: POOL.keys.length }); }
    if (mode === 'wake_worker') {
      const ghTok = String(process.env.VAM_GH_TOKEN || '').trim(), ghRepo = String(process.env.VAM_GH_REPO || POOL.ghRepo || 'baigiaidenroi-com/vam-2k7').trim();
      if (!ghTok) return res.status(200).json({ status: 'error', message: 'Chưa đặt VAM_GH_TOKEN trên Vercel.' });
      const rw = await fetch('https://api.github.com/repos/' + ghRepo + '/actions/workflows/vam-cloud-worker.yml/dispatches', {
        method: 'POST', headers: { Authorization: 'Bearer ' + ghTok, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json', 'User-Agent': 'VAM-Vercel-v4.4' },
        body: JSON.stringify({ ref: 'main', inputs: { trigger_reason: String(body.reason || 'vercel_wake') } })
      });
      return res.status(200).json(rw.status === 204 ? { status: 'ok', message: '⚡ Đã đánh thức Cloud Worker từ Vercel!' } : { status: 'error', message: 'GitHub HTTP ' + rw.status });
    }
    if (!loaded) return res.status(200).json({ status: 'error', message: 'Chưa nạp được dàn Gemini Key từ VAM Apps Script.' });
    const out = await generateSmart(body.prompt || '', { model: body.model || 'AUTO', jsonMode: !!body.jsonMode, maxTokens: body.maxTokens || 8192, temperature: body.temperature });
    return res.status(200).json(out.ok ? { status: 'ok', text: out.text, model: out.model, keyIndex: out.keyIndex, viaVercel: true } : { status: 'error', message: out.message });
  } catch (err) {
    return res.status(200).json({ status: 'error', message: 'Vercel Gateway Error: ' + String(err && err.message || err).slice(0, 160) });
  }
};
