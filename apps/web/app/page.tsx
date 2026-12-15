"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { PaperCard } from "@/components/PaperCard";
import { WhyDrawer } from "@/components/WhyDrawer";
import { ButtonLink, Empty, ErrorNote, Loading, PageHeader, coverageLine, fmtDate, fmtDateTime } from "@/components/ui";
import { client, useApi, type FeedbackAction, type RankedItem, type RankedPapers } from "@/lib/api";

function arrivalsLine(a: RankedPapers["arrivals"]): ReactNode {
  if (!a) return <span className="text-muted">The radar&apos;s first scan: nothing earlier to compare with.</span>;
  if (!a.newly_published && !a.newly_observed) return <span className="text-muted">Nothing new since the previous scan.</span>;
  return (
    <>
      Since the previous scan: <strong>{a.newly_published}</strong> newly published,{" "}
      <strong>{a.newly_observed}</strong> newly observed (older, but new to this radar).
    </>
  );
}

const EVENT_WORDS: Record<string, [string, string]> = {
  new_publication: ["new publication", "new publications"],
  retraction: ["retraction", "retractions"],
  correction: ["correction", "corrections"],
  expression_of_concern: ["expression of concern", "expressions of concern"],
  new_version: ["newly linked version", "newly linked versions"],
};

function eventsLine(events: RankedPapers["events"], radarId: string, hasPrevious: boolean): ReactNode {
  const entries = Object.entries(events ?? {});
  if (!hasPrevious) return null;
  if (!entries.length) return <span className="text-muted">No new publications or revisions in this scan.</span>;
  const words = entries.map(([k, n]) => `${n} ${(EVENT_WORDS[k] ?? [k.replaceAll("_", " "), k.replaceAll("_", " ")])[n === 1 ? 0 : 1]}`);
  return (
    <>
      What changed: {words.join(", ")}.{" "}
      <Link href={`/whats-new?radar=${encodeURIComponent(radarId)}`} className="text-accent hover:underline">
        See What&apos;s New
      </Link>
    </>
  );
}

function feedbackLine(run: RankedPapers["run"]): ReactNode {
  const e = run.feedback_effect;
  if (!e) return null;
  const p = run.profile ?? {};
  const members = p.feedback_members && Object.entries(p.feedback_members);
  const whose = members ? "The members' feedback" : "Your feedback";
  const given = members
    ? members.map(([name, c]) => `${name}: ${c.positive} saved or relevant, ${c.negative} not relevant`).join("; ")
    : `${p.feedback_positive ?? 0} saved or relevant, ${p.feedback_negative ?? 0} not relevant`;
  const changes = [
    e.moved_up && `${e.moved_up} moved up`,
    e.moved_down && `${e.moved_down} moved down`,
    e.entered.length && `${e.entered.length} brought in`,
  ].filter(Boolean);
  return changes.length ? (
    <>
      {whose} ({given}) changed this list: {changes.join(", ")}, compared with the same run ranked without it.
    </>
  ) : (
    <span className="text-muted">{whose} ({given}) was applied but didn&apos;t change this list&apos;s order.</span>
  );
}

function Feed({ radarId, runId, readOnly }: { radarId: string; runId?: string; readOnly: boolean }) {
  const { data, error, loading, setData } = useApi(() => client.papers(radarId, runId), [radarId, runId]);
  const [why, setWhy] = useState<string | undefined>();
  const [busy, setBusy] = useState<string | undefined>();
  const [actionError, setActionError] = useState<Error | undefined>();

  async function toggle(item: RankedItem, action: FeedbackAction) {
    const on = action === "save" ? item.saved : action === "dismiss" ? item.dismissed : item.feedback.includes(action);
    setBusy(item.paper_id);
    setActionError(undefined);
    try {
      // The API answers with the current paper ID, which differs from the item's if the paper was merged.
      const { paper_id: id, state } = await client.feedback(radarId, item.paper_id, action, on);
      setData((d) =>
        d && {
          ...d,
          items: d.items.map((it) =>
            it.paper_id === item.paper_id
              ? {
                  ...it,
                  saved: state.save.includes(id),
                  dismissed: state.dismiss.includes(id),
                  feedback: Object.keys(state).filter((a) => state[a].includes(id)),
                }
              : it,
          ),
        },
      );
    } catch (e) {
      setActionError(e as Error);
    } finally {
      setBusy(undefined);
    }
  }

  if (error) return <ErrorNote error={error} />;
  if (loading && !data) return <Loading />;
  if (!data) return null;
  const run = data.run;
  const partial = run.coverage.filter((c) => c.status !== "ok" || c.truncated);
  return (
    <>
      <div className="mb-4 rounded-lg border border-border bg-surface px-4 py-3 text-sm">
        <p>
          {runId ? "Earlier run" : "Latest run"} from <strong>{fmtDateTime(run.executed_at)}</strong>, covering papers up to{" "}
          {fmtDate(run.as_of)} · {run.n_candidates.toLocaleString()} candidates → {run.n_items} recommended · {run.mode} mode
          {run.trigger === "scheduled" && " · scheduled"}
        </p>
        <p data-testid="arrivals" className="mt-1">
          {arrivalsLine(data.arrivals)}
        </p>
        <p data-testid="events-line" className="mt-1">
          {eventsLine(data.events, radarId, !!data.previous_run_id)}
        </p>
        {run.feedback_effect && (
          <p data-testid="feedback-effect" className="mt-1">
            {feedbackLine(run)}
          </p>
        )}
        {partial.length > 0 && (
          <ul className="mt-1 text-xs text-muted">
            {partial.map((c) => (
              <li key={c.source}>{coverageLine(c)}</li>
            ))}
          </ul>
        )}
        {runId && (
          <p className="mt-1">
            <Link href={`/?radar=${encodeURIComponent(radarId)}`} className="text-accent hover:underline">
              Back to the latest run
            </Link>
          </p>
        )}
      </div>
      <ErrorNote error={actionError} />
      {data.items.length === 0 ? (
        <Empty title="This run recommended nothing">
          The sources returned no papers in the window that passed the radar&apos;s filters.{" "}
          <Link className="text-accent hover:underline" href={`/radars/${encodeURIComponent(radarId)}`}>
            Check the radar
          </Link>
          .
        </Empty>
      ) : (
        <ol className="space-y-3" aria-label="Recommended papers">
          {data.items.map((it) => (
            <PaperCard
              key={it.paper_id}
              paperId={it.paper_id}
              rank={it.rank}
              paper={it.paper}
              features={it.features}
              flags={it.flags}
              arrival={it.arrival}
              why={it.why}
              saved={it.saved}
              dismissed={it.dismissed}
              busy={busy === it.paper_id}
              readOnly={readOnly}
              membersFeedback={it.members_feedback}
              onSave={() => toggle(it, "save")}
              onDismiss={() => toggle(it, "dismiss")}
              onWhy={() => setWhy(it.paper_id)}
            />
          ))}
        </ol>
      )}
      <p className="mt-6 text-xs text-muted">
        Feedback applies from the radar&apos;s next scan: dismissed papers aren&apos;t recommended again, saved papers move to
        your Library, and saved or relevant papers pull the radar&apos;s interest profile toward papers like them (not
        relevant ones push it away).
      </p>
      {why && (
        <WhyDrawer
          paperId={why}
          radarId={radarId}
          runId={run.run_id}
          feedback={data.items.find((it) => it.paper_id === why)?.feedback ?? []}
          busy={busy === why}
          onJudge={
            readOnly
              ? undefined
              : (action) => {
                  const item = data.items.find((it) => it.paper_id === why);
                  if (item) toggle(item, action);
                }
          }
          onClose={() => setWhy(undefined)}
        />
      )}
    </>
  );
}

function ForYou() {
  const params = useSearchParams();
  const router = useRouter();
  const { data: radars, error, loading } = useApi(() => client.radars(), []);
  const withRuns = useMemo(
    () =>
      (radars ?? [])
        .filter((r) => r.n_runs > 0)
        .sort((a, b) => (b.latest_run?.executed_at ?? "").localeCompare(a.latest_run?.executed_at ?? "")),
    [radars],
  );
  const selected = params.get("radar") ?? withRuns[0]?.radar_id;
  const runId = params.get("run") ?? undefined;
  const current = radars?.find((r) => r.radar_id === selected);

  if (error) return <ErrorNote error={error} />;
  if (loading && !radars) return <Loading />;
  if (!radars?.length) {
    return (
      <>
        <PageHeader title="For You" />
        <Empty title="No radars yet">
          <p>A radar watches the literature on a topic and ranks what it finds for you.</p>
          <div className="mt-4">
            <ButtonLink href="/radars/new" variant="primary">
              Create a radar
            </ButtonLink>
          </div>
        </Empty>
      </>
    );
  }
  if (!withRuns.length || !current) {
    return (
      <>
        <PageHeader title="For You" />
        <Empty title="No scans yet">
          Run a scan from{" "}
          <Link href="/radars" className="text-accent hover:underline">
            Radars
          </Link>{" "}
          to get recommendations.
        </Empty>
      </>
    );
  }
  return (
    <>
      <PageHeader
        title="For You"
        subtitle={current.description || current.config?.research_question || undefined}
        actions={<ButtonLink href={`/radars/${encodeURIComponent(current.radar_id)}`}>Radar and history</ButtonLink>}
      />
      {withRuns.length > 1 && (
        <div role="tablist" aria-label="Radars" className="mb-4 flex flex-wrap gap-2">
          {withRuns.map((r) => (
            <button
              key={r.radar_id}
              role="tab"
              aria-selected={r.radar_id === selected}
              onClick={() => router.push(`/?radar=${encodeURIComponent(r.radar_id)}`)}
              className={`rounded-full border px-3 py-1 text-sm ${
                r.radar_id === selected ? "border-accent bg-accent-soft text-accent" : "border-border text-muted hover:text-text"
              }`}
            >
              {r.title}
            </button>
          ))}
        </div>
      )}
      {withRuns.length === 1 && <h2 className="mb-3 font-medium">{current.title}</h2>}
      <Feed key={`${selected}:${runId ?? ""}`} radarId={current.radar_id} runId={runId} readOnly={current.role === "viewer"} />
    </>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <ForYou />
    </Suspense>
  );
}
