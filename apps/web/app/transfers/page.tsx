"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";
import { Button, Card, Empty, ErrorNote, Loading, PageHeader } from "@/components/ui";
import { useMe } from "@/components/Session";
import { client, useApi, type TransferItem, type TransferLabel } from "@/lib/api";

const LABELS: { value: TransferLabel; label: string; help: string }[] = [
  { value: "useful", label: "Useful", help: "I would follow this up for the question." },
  { value: "plausible", label: "Plausible", help: "It could apply, but isn't worth following up, or the paper doesn't say enough." },
  { value: "not_a_transfer", label: "Not a transfer", help: "It doesn't apply, the paper doesn't really use the method, or it isn't another field." },
];
const NAME_KEY = "carousel.annotator";

function Item({ item, annotator, onJudged }: { item: TransferItem; annotator: string; onJudged: (x: TransferItem) => void }) {
  const [note, setNote] = useState(item.note ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<Error | undefined>();
  const href = item.doi ? `https://doi.org/${item.doi}` : item.url;

  async function judge(judgment: TransferLabel) {
    setSaving(true);
    setError(undefined);
    try {
      const saved = await client.judgeTransfer({ key: item.key, annotator, judgment, note: note.trim() || null });
      onJudged({ ...item, judgment: saved.judgment, note: saved.note, judged_at: saved.judged_at });
    } catch (e) {
      setError(e as Error);
    } finally {
      setSaving(false);
    }
  }

  return (
    <li data-testid="transfer-item" data-key={item.key} data-judgment={item.judgment ?? ""}>
      <Card>
        <h2 className="font-serif text-lg font-semibold">
          {href ? (
            <a href={href} target="_blank" rel="noreferrer" className="hover:underline">
              {item.title ?? item.paper_id}
            </a>
          ) : (
            (item.title ?? item.paper_id)
          )}
        </h2>
        <p className="mt-1 text-sm">
          Uses <strong>{item.method}</strong> in {item.field}. Could it apply to {item.question ? <>&ldquo;{item.question}&rdquo;</> : "this radar's work"}?
        </p>
        {item.quote && (
          <blockquote className="mt-2 border-l-2 border-border pl-2 text-sm text-muted">
            &ldquo;{item.quote}&rdquo; ({item.section ?? "abstract"})
          </blockquote>
        )}
        <label className="mt-3 block text-sm">
          <span className="text-muted">Note (optional)</span>
          <textarea
            rows={2}
            maxLength={2000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className="mt-1 w-full rounded-md border border-border bg-surface px-3 py-2 text-sm"
          />
        </label>
        <div role="group" aria-label={`Judge: ${item.title ?? item.paper_id}`} className="mt-3 flex flex-wrap items-center gap-2">
          {LABELS.map((l) => (
            <Button
              key={l.value}
              title={l.help}
              aria-pressed={item.judgment === l.value}
              variant={item.judgment === l.value ? "primary" : "secondary"}
              disabled={saving}
              onClick={() => judge(l.value)}
            >
              {l.label}
            </Button>
          ))}
          {item.judgment && note.trim() !== (item.note ?? "") && (
            <Button variant="ghost" disabled={saving} onClick={() => judge(item.judgment!)}>
              Save note
            </Button>
          )}
        </div>
        <ErrorNote error={error} />
      </Card>
    </li>
  );
}

function Queue({ annotator, radarId }: { annotator: string; radarId?: string }) {
  const { data, error, loading, setData } = useApi(() => client.transferQueue(annotator, radarId), [annotator, radarId]);
  if (error) return <ErrorNote error={error} />;
  if (loading && !data) return <Loading />;
  if (!data?.items.length) {
    return (
      <Empty title="No method transfers to judge">
        A scan offers one when a paper from a distant field uses a method in your radar&apos;s methods profile. It needs the shared
        topic map.
      </Empty>
    );
  }
  const judged = data.items.filter((x) => x.judgment).length;
  return (
    <>
      <p role="status" data-testid="progress" className="mb-3 text-sm text-muted">
        {judged} of {data.items.length} judged by {annotator}. You see only your own judgments.
      </p>
      <ul className="space-y-3">
        {data.items.map((x) => (
          <Item
            key={`${annotator}:${x.key}`}
            item={x}
            annotator={annotator}
            onJudged={(n) => setData((d) => d && { ...d, items: d.items.map((y) => (y.key === n.key ? n : y)) })}
          />
        ))}
      </ul>
    </>
  );
}

function Transfers() {
  const radarId = useSearchParams().get("radar") ?? undefined;
  const me = useMe();
  const [named, setAnnotator] = useState("");
  const annotator = me?.multi_user ? me.user_id : named; // with users, people judge as themselves
  const [draft, setDraft] = useState("");
  useEffect(() => {
    const saved = window.localStorage.getItem(NAME_KEY) ?? "";
    setAnnotator(saved);
    setDraft(saved);
  }, []);

  function start(e: FormEvent) {
    e.preventDefault();
    const name = draft.trim();
    window.localStorage.setItem(NAME_KEY, name);
    setAnnotator(name);
  }

  return (
    <>
      <PageHeader
        title="Judge method transfers"
        subtitle="Each is a hypothesis: a method from your radar, used in a distant field. Say whether it is worth anything to the question."
      />
      <form onSubmit={start} className="mb-4 flex flex-wrap items-end gap-2 text-sm">
        {!me?.multi_user && (
          <>
            <label>
              <span className="block text-muted">Your name or initials (use the same each time)</span>
              <input
                required
                maxLength={64}
                pattern="[\p{L}\p{N}_ .'\-]+"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                className="mt-1 rounded-md border border-border bg-surface px-3 py-1.5"
              />
            </label>
            <Button type="submit">{annotator ? "Change" : "Start"}</Button>
          </>
        )}
        {annotator && (
          <a
            className="ml-auto text-accent hover:underline"
            href={`/api/v1/transfers/judgments.json${radarId ? `?radar_id=${encodeURIComponent(radarId)}` : ""}`}
            download="transfer-judgments.json"
          >
            Export all judgments
          </a>
        )}
      </form>
      <dl className="mb-5 grid grid-cols-[8rem_1fr] gap-x-3 gap-y-1 text-sm">
        {LABELS.map((l) => (
          <div key={l.value} className="contents">
            <dt className="font-medium">{l.label}</dt>
            <dd className="text-muted">{l.help}</dd>
          </div>
        ))}
      </dl>
      {annotator && <Queue annotator={annotator} radarId={radarId} />}
    </>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <Transfers />
    </Suspense>
  );
}
