"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { PaperMeta, PaperTitle } from "@/components/PaperCard";
import { useMe } from "@/components/Session";
import { WhyDrawer } from "@/components/WhyDrawer";
import { Button, Empty, ErrorNote, Loading, PageHeader, fmtDate } from "@/components/ui";
import { client, useApi, type LibraryItem, type ZoteroPush } from "@/lib/api";

const FORMATS = [
  { value: "bibtex", label: "BibTeX" },
  { value: "ris", label: "RIS" },
  { value: "csl", label: "CSL-JSON" },
] as const;

export default function LibraryPage() {
  const me = useMe();
  const { data, error, loading, setData } = useApi(() => client.library(), []);
  const [radar, setRadar] = useState("");
  const [why, setWhy] = useState<LibraryItem | undefined>();
  const [actionError, setActionError] = useState<Error | undefined>();
  const { data: zotero } = useApi(() => client.zotero(), []);
  const [pushing, setPushing] = useState(false);
  const [pushed, setPushed] = useState<ZoteroPush | undefined>();

  const radars = useMemo(() => {
    const m = new Map<string, string>();
    (data ?? []).forEach((x) => m.set(x.radar_id, x.radar_title ?? x.radar_id));
    return [...m.entries()];
  }, [data]);
  const shown = (data ?? []).filter((x) => !radar || x.radar_id === radar);

  async function unsave(item: LibraryItem) {
    setActionError(undefined);
    try {
      await client.feedback(item.radar_id, item.paper_id, "save", true);
      setData(await client.library()); // another member may still have it saved
    } catch (e) {
      setActionError(e as Error);
    }
  }

  async function push() {
    setActionError(undefined);
    setPushed(undefined);
    setPushing(true);
    try {
      setPushed(await client.pushToZotero(radar || undefined));
    } catch (e) {
      setActionError(e as Error);
    } finally {
      setPushing(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Library"
        subtitle={me?.multi_user ? "Papers saved in your radars, by you and the other members." : "Papers you saved. They stay here across scans."}
        actions={
          radars.length > 1 && (
            <label className="text-sm">
              <span className="sr-only">Radar</span>
              <select
                value={radar}
                onChange={(e) => setRadar(e.target.value)}
                className="rounded-md border border-border bg-surface px-2 py-1.5"
              >
                <option value="">All radars</option>
                {radars.map(([id, title]) => (
                  <option key={id} value={id}>
                    {title}
                  </option>
                ))}
              </select>
            </label>
          )
        }
      />
      <ErrorNote error={error ?? actionError} />
      {shown.length > 0 && (
        <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
          <span className="text-muted">Export {radar ? "this radar's" : "all"} saved papers:</span>
          {FORMATS.map((f) => (
            <a key={f.value} href={client.citationsUrl(f.value, radar || undefined)} download className="text-accent hover:underline">
              {f.label}
            </a>
          ))}
          {zotero?.configured && (
            <Button onClick={push} disabled={pushing}>
              {pushing ? "Sending to Zotero…" : "Send to Zotero"}
            </Button>
          )}
        </div>
      )}
      <div role="status" data-testid="zotero-result" className="text-sm">
        {pushed && (
          <p className="mb-4">
            Zotero: {pushed.created.length} added
            {pushed.added_to_collection.length > 0 && <>, {pushed.added_to_collection.length} put in the collection</>},{" "}
            {pushed.already_there.length} already there.
            {pushed.failed.length > 0 && (
              <span className="text-bad">
                {" "}
                {pushed.failed.length} refused: {pushed.failed.map((f) => f.error).join("; ")}
              </span>
            )}
          </p>
        )}
      </div>
      {loading && !data ? (
        <Loading />
      ) : shown.length === 0 ? (
        <Empty title="Nothing saved yet">
          Save papers from{" "}
          <Link href="/" className="text-accent hover:underline">
            For You
          </Link>{" "}
          to keep them here.
        </Empty>
      ) : (
        <ul className="space-y-3" aria-label="Saved papers">
          {shown.map((x) => (
            <li key={`${x.radar_id}:${x.paper_id}`} data-testid="library-item" className="rounded-lg border border-border bg-surface p-4">
              <PaperTitle paper={x.paper} />
              <PaperMeta paper={x.paper} />
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-muted">
                  Saved from {x.radar_title ?? x.radar_id} on {fmtDate(x.saved_at)}
                  {me?.multi_user && !!x.saved_by?.length && <> by {x.saved_by.join(", ")}</>}
                  {x.paper.doi && (
                    <>
                      {" "}
                      · DOI{" "}
                      <a className="hover:underline" href={`https://doi.org/${x.paper.doi}`} target="_blank" rel="noreferrer">
                        {x.paper.doi}
                      </a>
                    </>
                  )}
                </p>
                <div className="flex gap-2">
                  <Button variant="ghost" onClick={() => setWhy(x)}>
                    Why this paper?
                  </Button>
                  {x.mine !== false && <Button onClick={() => unsave(x)}>Remove</Button>}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
      {why && <WhyDrawer paperId={why.paper_id} radarId={why.radar_id} onClose={() => setWhy(undefined)} />}
    </>
  );
}
