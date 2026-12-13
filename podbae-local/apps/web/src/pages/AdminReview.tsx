// Phase 5: "AI-powered, human-approved". Reviewers inspect each recommendation's evidence and approve / reject / defer it;
// approved items reach the creator in a Match Drop. Decisions and creator outcomes are captured for learning.
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'wouter';
import { Breakdown, Measure } from '../components/OpportunityCard';
import { AppLayout } from '../components/Layout';
import { Badge, Button, Card, Field, Input, Spinner, Textarea, toast } from '../components/ui';
import { api } from '../lib/api';

const REASONS: [string, string][] = [['weak_fit', 'Weak fit'], ['weak_evidence', 'Weak evidence'], ['brand_safety', 'Brand safety'],
  ['not_accessible', 'Not accessible for this creator'], ['duplicate', 'Duplicate'], ['wrong_timing', 'Wrong timing'],
  ['already_connected', 'Already connected'], ['other', 'Other']];
const STATUS_TONE: Record<string, any> = { pending: 'pink', approved: 'green', rejected: 'gray', deferred: 'default' };

function ReviewItem({ it, onDone }: { it: any; onDone: () => void }) {
  const [reason, setReason] = useState('');
  const [note, setNote] = useState('');
  const [when, setWhen] = useState('');
  const [open, setOpen] = useState(false);
  const c = it.card;
  const decide = async (action: string) => {
    try {
      await api.post(`/api/admin/review/${it.reviewId}`, { action, reason: reason || undefined, note: note || undefined,
        deliverAt: when ? new Date(when).toISOString() : undefined });
      toast(action === 'approve' ? (when ? 'Approved for a scheduled Match Drop' : 'Approved: delivered to the creator') : action === 'reject' ? 'Rejected' : 'Deferred');
      onDone();
    } catch (e: any) { toast(e.message); }
  };
  return (
    <Card className="space-y-2" data-testid="review-item">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Badge tone={STATUS_TONE[it.review?.status]}>{it.review?.status}</Badge>
        <Badge tone="pink">{it.kind === 'sponsor' ? 'sponsor' : c?.typeLabel ?? 'partner'}</Badge>
        <span>for <b>{it.memberShow}</b></span><span className="text-muted-foreground">→</span>
        <b>{c?.target?.title ?? c?.target?.name ?? it.manualTitle ?? it.targetId}</b>
        {it.review?.manual && <Badge tone="green">added by the team</Badge>}
        {it.cardStatus && it.cardStatus !== 'active' && <Badge tone="gray">card {it.cardStatus}</Badge>}
      </div>
      {c && (<>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Measure title="Fit" value={`${Math.round(c.fit?.value ?? 0)}`} sub={c.fit?.scoringVersion} tone="text-primary" />
          <Measure title="Evidence confidence" value={c.confidence?.level ?? '—'} sub={`${Math.round((c.confidence?.value ?? 0) * 100)}%`} tone="" />
          <Measure title="Commercial status" value={c.readiness?.label ?? '—'} sub={c.readiness?.reason} tone="" />
          <Measure title="Why now" value={c.whyNow?.[0]?.label ?? '—'} sub={c.whyNow?.[0]?.evidence?.[0]?.title} tone="text-sm" />
        </div>
        <p className="text-sm">{c.explanation?.text}</p>
        {(c.evidence?.events ?? []).slice(0, 2).map((e: any) => (
          <p key={e.eventId} className="text-xs italic text-muted-foreground">“{e.snippet}” ({e.show}, {e.date})</p>))}
        <button className="text-xs font-medium text-purple-600" onClick={() => setOpen(!open)}>{open ? 'Hide' : 'Show'} evidence, sources and reasons</button>
        {open && (<>
          <Breakdown o={c} />
          <table className="w-full text-xs"><thead><tr className="text-left text-muted-foreground"><th>Factor</th><th>Status</th><th>Sources (tier · confidence)</th></tr></thead>
            <tbody>{(c.sources ?? []).map((f: any) => (
              <tr key={f.factor} className="align-top"><td className="pr-2">{f.factor}</td><td className="pr-2">{f.status}{f.reason ? ` (${f.reason})` : ''}</td>
                <td>{(f.sources ?? []).map((x: any, i: number) => <span key={i} className="mr-2">{x.side} {x.field}: {x.tier} · {x.confidence}</span>)}</td></tr>))}</tbody></table>
        </>)}
      </>)}
      {it.review?.note && <p className="text-xs">Note: {it.review.note}</p>}
      {it.review?.status === 'pending' || it.review?.status === 'deferred' ? (
        <div className="flex flex-wrap items-end gap-2 border-t pt-2">
          <select className="h-9 rounded-md border border-input bg-card px-2 text-xs" value={reason} onChange={(e) => setReason(e.target.value)}>
            <option value="">Reason (needed to reject / defer)…</option>{REASONS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
          <Input className="h-9 w-56 text-xs" placeholder="Note for the record (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
          <Input className="h-9 w-48 text-xs" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} title="Deliver later (Match Drop time)" />
          <Button size="sm" onClick={() => decide('approve')}>Approve</Button>
          <Button size="sm" variant="outline" disabled={!reason} onClick={() => decide('defer')}>Defer</Button>
          <Button size="sm" variant="destructive" disabled={!reason} onClick={() => decide('reject')}>Reject</Button>
        </div>
      ) : <p className="text-xs text-muted-foreground">Decided by {it.review?.reviewer} · {it.review?.reason ?? ''} {it.review?.deliverAt ? `· delivers ${it.review.deliverAt.slice(0, 16).replace('T', ' ')}` : ''}</p>}
    </Card>
  );
}

export default function AdminReview() {
  const qc = useQueryClient();
  const [status, setStatus] = useState('pending');
  const [kind, setKind] = useState('');
  const [member, setMember] = useState('');
  const [manual, setManual] = useState({ memberShowId: '', kind: 'partner', targetId: '', title: '', note: '' });
  const queue = useQuery({ queryKey: ['a-review', status, kind, member],
    queryFn: () => api.get(`/api/admin/review/queue?status=${status}${kind ? `&kind=${kind}` : ''}${member ? `&memberShowId=${encodeURIComponent(member)}` : ''}&limit=60`) });
  const stats = useQuery({ queryKey: ['a-review-stats'], queryFn: () => api.get('/api/admin/review/stats') });
  const corr = useQuery({ queryKey: ['a-corrections'], queryFn: () => api.get('/api/admin/intel/corrections') });
  const refresh = () => { qc.invalidateQueries({ queryKey: ['a-review'] }); qc.invalidateQueries({ queryKey: ['a-review-stats'] }); };
  const st = stats.data;
  const items: any[] = queue.data?.items ?? [];
  return (
    <AppLayout admin>
      <h1 className="mb-1 text-3xl font-extrabold">Recommendation review</h1>
      <p className="mb-3 max-w-3xl text-sm text-muted-foreground">AI-powered, human-approved. Inspect the evidence, sources and reasons behind each
        recommendation, then approve, reject or defer it. Approved items reach the creator in a Match Drop. Every decision and every creator
        outcome is recorded so Vibe Logic can be calibrated against real results.
        {queue.data && <> Approval mode is <b>{queue.data.approvalRequired ? 'ON: creators only see approved items' : 'OFF: creators see all qualified items; rejections still hide them'}</b>.</>}</p>
      <div className="mb-3 flex flex-wrap gap-2 text-sm"><Link href="/admin" className="text-primary hover:underline">← Admin</Link>
        <Link href="/admin/sponsors/review" className="text-primary hover:underline">Sponsor detections</Link>
        <Link href="/admin/sponsors/brands" className="text-primary hover:underline">Brands</Link></div>
      {st && (
        <div className="mb-4 flex flex-wrap gap-2" data-testid="review-stats">
          {[['Pending', st.reviews?.pending], ['Approved', st.reviews?.approved], ['Rejected', st.reviews?.rejected], ['Deferred', st.reviews?.deferred],
            ['Approval rate', st.approvalRate == null ? '–' : `${Math.round(st.approvalRate * 100)}%`], ['Team-added', st.manual]].map(([l, v]) => (
            <Card key={l as string} className="px-4 py-2"><div className="text-lg font-extrabold text-primary">{v ?? 0}</div><div className="text-xs text-muted-foreground">{l}</div></Card>))}
          <Card className="px-4 py-2 text-xs"><div className="font-semibold">Outcome funnel</div>
            {Object.entries(st.funnel ?? {}).map(([k, v]) => <span key={k} className="mr-2">{k} <b>{v as number}</b></span>)}</Card>
        </div>)}
      <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            {['pending', 'approved', 'deferred', 'rejected', 'all'].map((x) => (
              <Button key={x} size="sm" variant={status === x ? 'default' : 'outline'} onClick={() => setStatus(x)}>{x}</Button>))}
            <select className="h-9 rounded-md border border-input bg-card px-2 text-sm" value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="">partners + sponsors</option><option value="partner">partners</option><option value="sponsor">sponsors</option></select>
            <Input className="h-9 w-48" placeholder="Member show id (shw_…)" value={member} onChange={(e) => setMember(e.target.value.trim())} />
            {member && <Button size="sm" variant="outline" onClick={async () => {
              try { const r: any = await api.post('/api/admin/review/drop', { memberShowId: member }); toast(`Match Drop released: ${r.items} item(s)`); refresh(); }
              catch (e: any) { toast(e.message); } }}>Release Match Drop now</Button>}
          </div>
          {queue.isLoading ? <Spinner /> : !items.length ? <Card className="text-sm text-muted-foreground">Nothing here.</Card>
            : <div className="space-y-3" data-testid="review-queue">{items.map((it) => <ReviewItem key={it.reviewId} it={it} onDone={refresh} />)}</div>}
        </div>
        <div className="space-y-3">
          <Card className="space-y-2" data-testid="manual-opportunity">
            <h3 className="font-semibold">Add a manually sourced opportunity</h3>
            <Field label="Member show id"><Input value={manual.memberShowId} onChange={(e) => setManual({ ...manual, memberShowId: e.target.value.trim() })} placeholder="shw_…" /></Field>
            <Field label="Type"><select className="h-10 w-full rounded-md border border-input bg-card px-2 text-sm" value={manual.kind}
              onChange={(e) => setManual({ ...manual, kind: e.target.value })}><option value="partner">Podcast partner</option><option value="sponsor">Sponsor</option></select></Field>
            <Field label="Target (show id, brand id or a short key)"><Input value={manual.targetId} onChange={(e) => setManual({ ...manual, targetId: e.target.value })} /></Field>
            <Field label="Title"><Input value={manual.title} onChange={(e) => setManual({ ...manual, title: e.target.value })} /></Field>
            <Field label="Why (shown to the creator)"><Textarea value={manual.note} onChange={(e) => setManual({ ...manual, note: e.target.value })} /></Field>
            <Button size="sm" disabled={!manual.memberShowId || !manual.targetId || !manual.title || !manual.note} onClick={async () => {
              try { await api.post('/api/admin/review/manual', manual); toast('Added and approved'); refresh(); setManual({ ...manual, targetId: '', title: '', note: '' }); }
              catch (e: any) { toast(e.message); } }}>Add opportunity</Button>
          </Card>
          <Card className="space-y-1" data-testid="corrections-log">
            <h3 className="font-semibold">Recent classification corrections</h3>
            {!(corr.data?.items ?? []).length ? <p className="text-xs text-muted-foreground">None yet. Creators and admins can correct a show's style, topics and guest-friendliness.</p>
              : corr.data.items.slice(0, 10).map((c: any, i: number) => (
                <p key={i} className="text-xs"><b>{c.field}</b> on {c.show_id} by {c.by}: {JSON.stringify(c.before)?.slice(0, 40)} → {JSON.stringify(c.after)?.slice(0, 60)}</p>))}
          </Card>
        </div>
      </div>
    </AppLayout>
  );
}
