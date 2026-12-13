import request from 'supertest';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { createApp } from '../src/app.js';
import { config } from '../src/config.js';
import { initDb, q, q1 } from '../src/db/client.js';
import { seedDatabase } from '../src/db/seed.js';
import { applyDailyOpportunityLimit } from '../src/services/opportunities.js';

const app = createApp();
const login = async (email: string, password: string) => {
  const agent = request.agent(app);
  expect((await agent.post('/api/auth/login').send({ email, password })).status).toBe(200);
  return agent;
};
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const EMAIL = /[\w.+-]+@[\w-]+(?:\.[\w-]+)+/;

const item = (n: number, extra: Record<string, unknown> = {}) => ({
  id: `opp_${n}`, member_show_id: 'shw_me', type: 'cross_promo', type_label: 'cross-promo', rank: n,
  target: { show_id: `shw_t${n}`, title: `Target ${n}`, is_member: n === 1, member_user_id: null, website: n === 2 ? 'https://t2.example' : null },
  fit: { value: 80 - n, note: 'Vibe Logic draft — pending founder approval', scoring_version: 'fit-draft-v1' },
  confidence: { value: 0.6, level: 'Medium' }, readiness: { level: n === 1 ? 'verified' : 'potential_lead', label: 'x' },
  conversion: { status: 'not_enough_data', label: 'Not enough data yet' }, why_now: [], evidence: { shared_topics: ['Comedy'] },
  explanation: { text: `Target ${n} could be a good cross-promo partner.` }, breakdown: { factors: [], used: [], missing: [], disabled: [] },
  ...extra,
});
const list = (items: any[], shownToday: string[] = []) => ({
  member_show_id: 'shw_me', state: items.length >= 3 ? 'ok' : items.length ? 'few' : 'no_match', items, shown_today_target_ids: shownToday,
  scoring_version: 'fit-draft-v1', status: 'draft-unapproved-by-founder', total_qualified: items.length, stale: false, job: null,
});

/** fake AI service: records every call; `opps` controls the list response */
function fakeAi(opps: () => any, extra: (url: string, init?: RequestInit) => Response | undefined = () => undefined) {
  const calls: { url: string; method: string; body: any }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? 'GET', body: init?.body ? JSON.parse(String(init.body)) : null });
    const x = extra(url, init);
    if (x) return x;
    if (url.includes('/claim')) return json(200, { show_id: 'shw_me' });
    if (url.includes('/v1/opportunities?')) return json(200, opps());
    if (url.includes('/v1/events')) return json(200, { recorded: [] });
    if (/\/v1\/opportunities\/opp_1$/.test(url)) return json(200, item(1, { target: { show_id: 'shw_t1', title: 'Target 1', is_member: true, member_user_id: String(memberUserId) } }));
    if (/\/v1\/opportunities\/opp_2$/.test(url)) return json(200, item(2));
    return json(404, {});
  }));
  return calls;
}
let memberUserId = 0;

beforeAll(async () => {
  await initDb();
  await seedDatabase();
  const pod = await q1(`SELECT p.id FROM podcasts p JOIN users u ON u.id = p.owner_user_id WHERE u.email = 'podcaster@podbae.local'`);
  await q(`INSERT INTO intel_links (podcast_id, intel_show_id, rss_url) VALUES ($1,'shw_me','https://me.test/feed.xml')
           ON CONFLICT (podcast_id) DO UPDATE SET intel_show_id = 'shw_me'`, [pod.id]);
  memberUserId = (await q1(`SELECT id FROM users WHERE email = 'founder@demo.podbae.local'`)).id;
});
afterEach(() => { vi.unstubAllGlobals(); config.engine = 'engine'; });

describe('daily allowance (pure)', () => {
  const its = [1, 2, 3, 4, 5].map((n) => ({ target: { show_id: `s${n}` } }));
  it('flirt: at most 3 per day, never padded', () => {
    expect(applyDailyOpportunityLimit(its, [], 3).items.map((i) => i.target.show_id)).toEqual(['s1', 's2', 's3']);
    expect(applyDailyOpportunityLimit(its.slice(0, 2), [], 3).items).toHaveLength(2);       // fewer qualify -> fewer shown
    expect(applyDailyOpportunityLimit([], [], 3).items).toHaveLength(0);
  });
  it('keeps today\'s items stable and does not refill slots used today (e.g. after a dismiss)', () => {
    const r = applyDailyOpportunityLimit(its.filter((i) => i.target.show_id !== 's1'), ['s1', 's2', 's3'], 3);
    expect(r.items.map((i) => i.target.show_id)).toEqual(['s2', 's3']);
    expect(applyDailyOpportunityLimit(its, ['s4'], 3).items.map((i) => i.target.show_id)).toEqual(['s1', 's2', 's4']);
  });
  it('commit: everything', () => expect(applyDailyOpportunityLimit(its, [], -1).items).toHaveLength(5));
});

describe('Layer 4 opportunities in the app (AI service mocked at the HTTP boundary)', () => {
  it('matches + predictions use the engine for podcast partners, apply the flirt limit and log impressions with positions', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    const calls = fakeAi(() => list([1, 2, 3, 4, 5].map((n) => item(n))));
    const r = await agent.get('/api/member/matches');
    expect(r.status).toBe(200);
    expect(r.body.engine).toBe('opportunity-engine');
    expect(r.body.opportunities.items).toHaveLength(3);                      // flirt tier
    expect(r.body.opportunities.limited).toBe(true);
    expect(r.body.matches.every((m: any) => m.targetType !== 'podcast')).toBe(true);   // legacy podcast rows replaced
    const ev = calls.filter((c) => c.url.endsWith('/v1/events')).at(-1)!;
    expect(ev.body.events.map((e: any) => [e.type, e.position])).toEqual([['impression', 1], ['impression', 2], ['impression', 3]]);
    expect(ev.body.events[0].idempotency_key).toMatch(/^imp:opp_1:\d+:\d{4}-\d{2}-\d{2}$/);
    const p = await agent.get('/api/predictions');
    expect(p.body.partnerOpportunities.items).toHaveLength(3);
    expect(p.body.predictions.every((x: any) => x.type !== 'podcast_swap')).toBe(true);
    expect(EMAIL.test(JSON.stringify(r.body.opportunities))).toBe(false);
  });

  it('fewer than 3 qualifying -> only those; none -> no-match state (never padded)', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    fakeAi(() => list([item(1)]));
    const few = await agent.get('/api/opportunities');
    expect(few.body.items).toHaveLength(1);
    expect(few.body.state).toBe('few');
    fakeAi(() => ({ ...list([]), message: 'No good match yet.', suggestions: [{ code: 'add_goals' }] }));
    const none = await agent.get('/api/opportunities');
    expect(none.body.items).toHaveLength(0);
    expect(none.body.state).toBe('no_match');
    expect(none.body.suggestions[0].code).toBe('add_goals');
  });

  it('AI service down -> the stored opportunities are still served with the "may be outdated" banner', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    fakeAi(() => list([1, 2].map((n) => item(n))));
    expect((await agent.get('/api/opportunities')).body.items).toHaveLength(2);
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('connect ECONNREFUSED'); }));
    const down = await agent.get('/api/opportunities');
    expect(down.status).toBe(200);
    expect(down.body.outdated).toBe(true);
    expect(down.body.items.map((i: any) => i.id)).toEqual(['opp_1', 'opp_2']);
    expect(down.body.message).toMatch(/may be outdated/);
    expect(down.body.cachedAt).toBeTruthy();
    const m = await agent.get('/api/member/matches');                         // the dashboard path degrades the same way
    expect(m.status).toBe(200);
    expect(m.body.opportunities.outdated).toBe(true);
  });

  it('dismiss requires a reason and forwards it; message opens a conversation with a member; invite records without e-mail', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    const calls = fakeAi(() => list([item(1)]));
    expect((await agent.post('/api/opportunities/opp_2/action').send({ action: 'dismiss' })).status).toBe(400);
    expect((await agent.post('/api/opportunities/opp_2/action').send({ action: 'dismiss', reason: 'too_big' })).status).toBe(200);
    const d = calls.filter((c) => c.url.endsWith('/v1/events')).at(-1)!;
    expect(d.body.events[0]).toMatchObject({ opportunity_id: 'opp_2', type: 'dismiss', reason: 'too_big' });

    const msg = await agent.post('/api/opportunities/opp_1/action').send({ action: 'message' });
    expect(msg.status).toBe(200);
    expect(msg.body.conversationId).toBeTruthy();
    expect(calls.filter((c) => c.url.endsWith('/v1/events')).at(-1)!.body.events[0].type).toBe('contact');
    expect((await agent.post('/api/opportunities/opp_2/action').send({ action: 'message' })).status).toBe(400);   // not a member

    const inv = await agent.post('/api/opportunities/opp_2/action').send({ action: 'invite' });
    expect(inv.status).toBe(200);
    const row = await q1('SELECT * FROM partnership_invites WHERE id = $1', [inv.body.inviteId]);
    expect(row).toMatchObject({ email: null, kind: 'podbae_invite', target_show_id: 'shw_t2', status: 'recorded' });
    expect((await agent.post('/api/opportunities/opp_1/action').send({ action: 'invite' })).status).toBe(400);    // already a member
  });

  it('an opportunity of another member cannot be acted on', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    fakeAi(() => list([]), (url) => (url.includes('/v1/opportunities/opp_x') ? json(200, { ...item(9), member_show_id: 'shw_other' }) : undefined));
    expect((await agent.post('/api/opportunities/opp_x/action').send({ action: 'save' })).status).toBe(404);
  });

  it('ENGINE=legacy keeps the old tag-overlap scorer and never calls the engine', async () => {
    config.engine = 'legacy';
    const agent = await login('podcaster@podbae.local', 'demo123');
    const calls = fakeAi(() => list([item(1)]));
    const r = await agent.get('/api/member/matches');
    expect(r.body.engine).toBe('legacy');
    expect(r.body.opportunities).toBeUndefined();
    expect(calls.some((c) => c.url.includes('/v1/opportunities'))).toBe(false);
  });

  it('engine admin routes are admin-only', async () => {
    fakeAi(() => list([]), (url) => (url.includes('/admin/engine/metrics') ? json(200, { scoring_version: 'fit-draft-v1' }) : undefined));
    const user = await login('podcaster@podbae.local', 'demo123');
    expect((await user.get('/api/admin/engine/metrics')).status).toBe(403);
    expect((await request(app).post('/api/admin/engine/regenerate').send({ showId: 'shw_me' })).status).toBe(401);
    const admin = await login('admin@podbae.local', 'admin123');
    expect((await admin.get('/api/admin/engine/metrics')).body.scoringVersion).toBe('fit-draft-v1');
  });
});

describe('Layer 2 sponsor opportunities in the app (AI service mocked)', () => {
  const sItem = (n: number) => ({
    ...item(n), id: `sopp_${n}`, type: 'sponsor', type_label: 'sponsorship',
    target: { brand_id: `brd_${n}`, target_id: `brd_${n}`, name: `Brand ${n}`, title: `Brand ${n}`, domain: `brand${n}.com`, is_member: false },
    contact_status: { status: 'website_only', label: 'Official website only (not a verified contact)', website: `https://brand${n}.com` },
    readiness: { level: 'potential_lead', label: 'Potential lead' },
  });
  const sponsorAi = (items: any[], extra: (url: string) => Response | undefined = () => undefined) => {
    const calls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? 'GET'} ${url}`);
      const x = extra(url);
      if (x) return x;
      if (url.includes('/claim')) return json(200, {});
      if (url.includes('/v1/sponsor-opportunities?')) return json(200, { ...list(items), kind: 'sponsor' });
      if (url.includes('/v1/opportunities?')) return json(200, list([]));
      if (url.includes('/v1/events')) return json(200, { recorded: [] });
      if (/\/v1\/opportunities\/sopp_1$/.test(url)) return json(200, sItem(1));
      return json(404, {});
    }));
    return calls;
  };
  const setTier = (tier: string) => q(`UPDATE users SET tier = $1 WHERE email = 'podcaster@podbae.local'`, [tier]);

  it('Flirt sees a locked notice (no engine call); Date sees up to 2 per day; Commit sees all - never padded', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    await setTier('flirt');
    let calls = sponsorAi([1, 2, 3, 4].map(sItem));
    const f = await agent.get('/api/sponsor-opportunities');
    expect(f.body.state).toBe('locked');
    expect(f.body.items).toHaveLength(0);
    expect(calls.some((c) => c.includes('/v1/sponsor-opportunities'))).toBe(false);
    await setTier('date');
    calls = sponsorAi([1, 2, 3, 4].map(sItem));
    const d = await agent.get('/api/sponsor-opportunities');
    expect(d.body.items).toHaveLength(2);
    expect(d.body.limited).toBe(true);
    sponsorAi([sItem(1)]);
    expect((await agent.get('/api/sponsor-opportunities')).body.items).toHaveLength(1);       // fewer qualify -> fewer shown
    await setTier('commit');
    sponsorAi([1, 2, 3, 4].map(sItem));
    const c = await agent.get('/api/sponsor-opportunities');
    expect(c.body.items).toHaveLength(4);
    expect(EMAIL.test(JSON.stringify(c.body))).toBe(false);
    const m = await agent.get('/api/member/matches?type=sponsor');
    expect(m.body.sponsorOpportunities.items).toHaveLength(4);
    expect(m.body.matches.every((x: any) => x.targetType !== 'sponsor')).toBe(true);
    await setTier('flirt');
  });

  it('AI service down -> cached sponsor cards with the "may be outdated" banner', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    await setTier('commit');
    sponsorAi([sItem(1), sItem(2)]);
    expect((await agent.get('/api/sponsor-opportunities')).body.items).toHaveLength(2);
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('connect ECONNREFUSED'); }));
    const down = await agent.get('/api/sponsor-opportunities');
    expect(down.body.outdated).toBe(true);
    expect(down.body.items.map((i: any) => i.id)).toEqual(['sopp_1', 'sopp_2']);
    expect(down.body.message).toMatch(/may be outdated/);
    await setTier('flirt');
  });

  it('sponsor actions: Save / Dismiss with a sponsor reason / Mark as contacted; message and invite are refused', async () => {
    const agent = await login('podcaster@podbae.local', 'demo123');
    const calls = sponsorAi([sItem(1)]);
    expect((await agent.post('/api/opportunities/sopp_1/action').send({ action: 'message' })).status).toBe(400);
    expect((await agent.post('/api/opportunities/sopp_1/action').send({ action: 'invite' })).status).toBe(400);
    expect((await agent.post('/api/opportunities/sopp_1/action').send({ action: 'dismiss', reason: 'not_my_vibe' })).status).toBe(400);
    expect((await agent.post('/api/opportunities/sopp_1/action').send({ action: 'dismiss', reason: 'category_conflict' })).status).toBe(200);
    const c = await agent.post('/api/opportunities/sopp_1/action').send({ action: 'contacted' });
    expect(c.status).toBe(200);
    expect(c.body.note).toMatch(/did not contact/);
    const evs = calls.filter((x) => x.endsWith('/v1/events'));
    expect(evs.length).toBe(2);
  });
});

describe('Phase 4: advertiser company website -> Verified sponsor path (domain only, never by name)', () => {
  it('signup stores only the domain; an invalid website is refused', async () => {
    const base = { password: 'longenough1', orgName: 'BetterHelp', orgType: 'Emerging Brand', budgetMin: 300, categories: ['Comedy'], goals: ['sales'] };
    const bad = await request(app).post('/api/advertiser/register').send({ ...base, email: 'bad-site@test.local', website: 'not a url' });
    expect(bad.status).toBe(400);
    const ok = await request(app).post('/api/advertiser/register').send({ ...base, email: 'site@test.local', website: 'https://WWW.Example-Brand.com/about?x=1' });
    expect(ok.status).toBe(201);
    expect(ok.body.advertiser.website).toBe('example-brand.com');
  });

  it('campaign builder website updates the advertiser; sync sends ONLY advertisers with a domain (a name alone never matches)', async () => {
    const agent = request.agent(app);
    const reg = await agent.post('/api/advertiser/register').send({ email: 'camp-site@test.local', password: 'longenough1', orgName: 'Shopify',
      orgType: 'Agency', budgetMin: 300, categories: ['Comedy'], goals: ['sales'] });   // named like a real brand, but NO website
    expect(reg.status).toBe(201);
    expect(reg.body.advertiser.website).toBeNull();
    const sent: any[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes('/v1/sponsors/registrations')) {
        const body = JSON.parse(String(init?.body));
        sent.push(...body.advertisers);
        return json(200, { linked: body.advertisers.filter((a: any) => a.domain === 'drinkag1.com').length, unmatched: [] });
      }
      return json(404, {});
    }));
    const admin = await login('admin@podbae.local', 'admin123');
    const r = await admin.post('/api/admin/sponsors/sync-advertisers').send({});
    expect(r.status).toBe(200);
    expect(sent.every((a) => typeof a.domain === 'string' && a.domain.includes('.'))).toBe(true);
    const ids = new Set(sent.map((a) => a.advertiser_ref));
    expect(ids.has(String(reg.body.advertiser.id))).toBe(false);                       // name-only advertiser: never sent, never Verified
    expect(sent.some((a) => a.domain === 'drinkag1.com')).toBe(true);                   // seeded demo advertiser with a website
    expect(sent.some((a) => /@/.test(JSON.stringify(a)))).toBe(false);                  // no e-mail ever leaves for the AI service
    // the campaign builder's website field fills in the domain
    const c = await agent.post('/api/campaigns').send({ name: 'Spring', budgetMin: 300, website: 'shop.example.org' });
    expect(c.status).toBe(201);
    expect((await q1('SELECT website FROM advertisers WHERE id = $1', [reg.body.advertiser.id])).website).toBe('shop.example.org');
    expect((await agent.post('/api/campaigns').send({ name: 'Bad', budgetMin: 300, website: 'ftp://x' })).status).toBe(400);
  });
});

describe('Phase 5: outcomes, emerging advertisers, human review (AI service mocked)', () => {
  it('outcome actions are forwarded as events on partner and sponsor cards; unknown actions are refused', async () => {
    const sent: any[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes('/v1/events')) { sent.push(JSON.parse(String(init?.body)).events[0]); return json(200, { recorded: [] }); }
      if (/\/v1\/opportunities\/opp_2$/.test(url)) return json(200, item(2));
      if (/\/v1\/opportunities\/sopp_9$/.test(url)) return json(200, { ...item(9), id: 'sopp_9', type: 'sponsor', target: { brand_id: 'b9' } });
      return json(404, {});
    }));
    const agent = await login('podcaster@podbae.local', 'demo123');
    for (const [id, a] of [['opp_2', 'reply'], ['opp_2', 'deal'], ['sopp_9', 'meeting'], ['sopp_9', 'helpful']] as const) {
      const r = await agent.post(`/api/opportunities/${id}/action`).send({ action: a });
      expect(r.status, `${id} ${a}`).toBe(200);
    }
    expect(sent.map((e) => e.type)).toEqual(['reply', 'deal', 'meeting', 'helpful']);
    expect((await agent.post('/api/opportunities/opp_2/action').send({ action: 'teleport' })).status).toBe(400);
  });

  it('emerging advertisers follow the sponsor tier gate (Flirt locked)', async () => {
    const calls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string) => { calls.push(url); return json(200, { items: [{ domain: 'x.com' }], total: 1 }); }));
    await q(`UPDATE users SET tier = 'flirt' WHERE email = 'podcaster@podbae.local'`);
    const agent = await login('podcaster@podbae.local', 'demo123');
    expect((await agent.get('/api/sponsors/emerging')).body.state).toBe('locked');
    expect(calls.some((c) => c.includes('/emerging'))).toBe(false);
    await q(`UPDATE users SET tier = 'commit' WHERE email = 'podcaster@podbae.local'`);
    const r = await agent.get('/api/sponsors/emerging');
    expect(r.body.state).toBe('ok');
    expect(r.body.items[0].domain).toBe('x.com');
    await q(`UPDATE users SET tier = 'flirt' WHERE email = 'podcaster@podbae.local'`);
  });

  it('review routes are admin-only and pass the reviewer name, never an e-mail', async () => {
    const bodies: any[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.body) bodies.push(JSON.parse(String(init.body)));
      return json(200, url.includes('/queue') ? { items: [], counts: {} } : { ok: true });
    }));
    const member = await login('podcaster@podbae.local', 'demo123');
    expect((await member.get('/api/admin/review/queue')).status).toBe(403);
    const admin = await login('admin@podbae.local', 'admin123');
    expect((await admin.get('/api/admin/review/queue?status=pending')).status).toBe(200);
    expect((await admin.post('/api/admin/review/12').send({ action: 'reject', reason: 'weak_fit' })).status).toBe(200);
    expect((await admin.post('/api/admin/review/drop').send({ memberShowId: 'shw_me' })).status).toBe(200);
    expect(bodies.every((b) => b.reviewer && !/@/.test(b.reviewer))).toBe(true);
  });
});
