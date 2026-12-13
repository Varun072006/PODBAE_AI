// Phase 5 (founder feedback) creator-facing pieces: Match Drop notes + team-curated items, emerging advertisers, timely ideas.
import { useQuery } from '@tanstack/react-query';
import { CalendarHeart, ExternalLink, Lightbulb, Sprout, Users } from 'lucide-react';
import { api } from '../lib/api';
import { Badge, Card, Spinner } from './ui';

/** "Being reviewed" note (approval mode) + opportunities added by the PodBae team by hand. */
export function MatchDropNotes({ data, kind }: { data: any; kind: 'partner' | 'sponsor' }) {
  const waiting = data?.approval?.awaitingReview ?? 0;
  const curated: any[] = data?.curated ?? [];
  return (
    <>
      {data?.approval?.required && waiting > 0 && (
        <p data-testid="awaiting-review" className="rounded-lg bg-secondary/60 p-3 text-sm">
          {waiting} more {kind === 'sponsor' ? 'sponsor' : 'partner'} recommendation{waiting === 1 ? ' is' : 's are'} being reviewed by the PodBae team
          and will arrive in your next Match Drop.</p>)}
      {curated.length > 0 && (
        <div className="space-y-2" data-testid="curated-items">{curated.map((c) => (
          <Card key={c.reviewId} className="flex items-start gap-3 border-primary/40 bg-primary/5">
            <Users className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
            <div className="text-sm"><div className="flex flex-wrap items-center gap-1.5"><b>{c.title}</b><Badge tone="green">From the PodBae team</Badge></div>
              <p className="text-muted-foreground">{c.note}</p></div>
          </Card>))}</div>)}
    </>
  );
}

/** Founder's third advertiser type: businesses talked about on similar shows that have not advertised on podcasts yet. */
export function EmergingAdvertisers() {
  const { data, isLoading } = useQuery({ queryKey: ['emerging-advertisers'], queryFn: () => api.get('/api/sponsors/emerging') });
  if (isLoading) return <Spinner />;
  if (!data || data.state !== 'ok') return null;
  const items: any[] = data.items ?? [];
  return (
    <section className="space-y-2" data-testid="emerging-advertisers">
      <h3 className="flex items-center gap-2 font-semibold"><Sprout className="h-4 w-4 text-primary" />Emerging advertisers
        <span className="text-sm font-normal text-muted-foreground">talked about on shows like yours, no podcast ad seen yet</span></h3>
      {!items.length ? <p className="text-sm text-muted-foreground">None found yet for your show.</p> : (
        <div className="grid gap-2 md:grid-cols-2">{items.slice(0, 6).map((x) => (
          <Card key={x.domain} className="space-y-1 py-3 text-sm">
            <div className="flex flex-wrap items-center gap-1.5"><b>{x.name}</b>
              <Badge tone="gray">{x.organisation === 'nonprofit' ? 'Nonprofit' : 'Business'}</Badge><Badge tone="pink">Discovery lead</Badge>
              {x.mentionedOnYourShow && <Badge tone="green">You mention them</Badge>}</div>
            <p className="text-xs text-muted-foreground">Mentioned {x.nMentions}× on {x.nSimilarShows} similar show{x.nSimilarShows === 1 ? '' : 's'}
              {x.lastSeen ? ` · last ${x.lastSeen}` : ''}</p>
            {x.evidence?.[0] && <p className="text-xs italic text-muted-foreground">“{x.evidence[0].snippet}” ({x.evidence[0].show})</p>}
            <a className="inline-flex items-center gap-1 text-xs text-primary hover:underline" href={x.website} target="_blank" rel="noopener noreferrer nofollow">
              <ExternalLink className="h-3 w-3" />{x.domain}</a>
          </Card>))}</div>)}
      <p className="text-xs text-muted-foreground">{data.definition}</p>
    </section>
  );
}

/** Proactive, rule-based ideas about the creator's own show: anniversary, episode milestone, cultural calendar. */
export function TimelyIdeas() {
  const { data, isLoading } = useQuery({ queryKey: ['timely-ideas'], queryFn: () => api.get('/api/intel/my/signals') });
  if (isLoading) return null;
  const ideas: any[] = data?.ideas ?? [];
  if (!ideas.length) return null;
  return (
    <Card className="space-y-2" data-testid="timely-ideas">
      <h3 className="flex items-center gap-2 font-semibold"><Lightbulb className="h-4 w-4 text-primary" />Timely ideas for your show</h3>
      <ul className="space-y-1.5 text-sm">{ideas.slice(0, 4).map((i, k) => (
        <li key={k} className="flex gap-2"><CalendarHeart className="mt-0.5 h-4 w-4 shrink-0 text-pink-500" />
          <div><b>{i.title}</b>
            {i.code === 'cultural_event' && <span className="text-muted-foreground"> · {i.running ? 'now' : `starts in ${i.days_until} days`} ({i.starts} to {i.ends}) · matches {(i.matched_topics ?? []).join(', ')}</span>}
            {i.code === 'anniversary' && <span className="text-muted-foreground"> · {i.date} (in {i.days_until} days)</span>}
            {i.code === 'episode_milestone' && <span className="text-muted-foreground"> · {i.episodes_to_go} episode{i.episodes_to_go === 1 ? '' : 's'} to go</span>}
            <div className="text-xs text-muted-foreground">{i.suggestion}</div></div></li>))}</ul>
    </Card>
  );
}
