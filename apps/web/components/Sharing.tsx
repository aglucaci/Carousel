"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { client, useApi, type Radar, type Role } from "@/lib/api";
import { useMe } from "./Session";
import { Badge, Button, Card, ErrorNote } from "./ui";

const ROLES: { value: Role; label: string; help: string }[] = [
  { value: "viewer", label: "Viewer", help: "reads everything" },
  { value: "editor", label: "Editor", help: "also scans, changes the radar, and gives feedback" },
  { value: "owner", label: "Owner", help: "also shares it" },
];

function RoleSelect({ value, onChange, disabled, label }: { value: Role; onChange: (r: Role) => void; disabled?: boolean; label: string }) {
  return (
    <select
      aria-label={label}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value as Role)}
      className="rounded-md border border-border bg-surface px-2 py-1.5 text-sm"
    >
      {ROLES.map((r) => (
        <option key={r.value} value={r.value}>
          {r.label}
        </option>
      ))}
    </select>
  );
}

/** Who can see the radar; owners share it, and anyone can leave. Hidden on a single-user server. */
export function SharingCard({ radar }: { radar: Radar }) {
  const me = useMe();
  return me?.multi_user ? <Sharing radar={radar} me={me.user_id} /> : null;
}

function Sharing({ radar, me }: { radar: Radar; me: string }) {
  const id = radar.radar_id;
  const router = useRouter();
  const { data, error, setData } = useApi(() => client.members(id), [id]);
  const [user, setUser] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [busy, setBusy] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const [actionError, setActionError] = useState<Error | undefined>();
  const owner = data?.find((m) => m.user_id === me)?.role === "owner";

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setActionError(undefined);
    try {
      await action();
    } catch (e) {
      setActionError(e as Error);
    } finally {
      setBusy(false);
    }
  }
  const add = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      setData(await client.setMember(id, user.trim(), role));
      setUser("");
    });
  };
  const leave = () =>
    run(async () => {
      await client.removeMember(id, me);
      router.push("/radars");
    });

  return (
    <Card className="space-y-3">
      <h2 className="font-medium">
        Sharing {data && <Badge>{data.length === 1 ? "only you" : `${data.length} people`}</Badge>}
      </h2>
      <ErrorNote error={error} />
      <ul aria-label="Members" className="space-y-1.5 text-sm">
        {(data ?? []).map((m) => (
          <li key={m.user_id} data-testid="member" data-user={m.user_id} className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1">
              {m.name} {m.name !== m.user_id && <span className="text-muted">({m.user_id})</span>}
              {m.user_id === me && <span className="text-muted"> · you</span>}
            </span>
            {owner ? (
              <RoleSelect
                label={`Role of ${m.name}`}
                value={m.role}
                disabled={busy}
                onChange={(r) => run(async () => setData(await client.setMember(id, m.user_id, r)))}
              />
            ) : (
              <span className="text-muted">{ROLES.find((r) => r.value === m.role)?.label}</span>
            )}
            {owner && m.user_id !== me && (
              <Button variant="ghost" disabled={busy} onClick={() => run(async () => setData(await client.removeMember(id, m.user_id)))}>
                Remove
              </Button>
            )}
          </li>
        ))}
      </ul>
      {owner && (
        <form onSubmit={add} className="flex flex-wrap items-end gap-2 text-sm">
          <label>
            <span className="mb-1 block text-muted">Share with (user ID)</span>
            <input
              required
              value={user}
              onChange={(e) => setUser(e.target.value)}
              className="rounded-md border border-border bg-surface px-2 py-1.5"
            />
          </label>
          <RoleSelect label="Role" value={role} onChange={setRole} disabled={busy} />
          <Button type="submit" disabled={busy}>
            Share
          </Button>
        </form>
      )}
      <p className="text-xs text-muted">
        {ROLES.map((r) => `${r.label}: ${r.help}`).join(". ")}. Each member&apos;s feedback is shown with their name and counts equally
        in the ranking.
      </p>
      {leaving ? (
        <p className="flex flex-wrap items-center gap-2 text-sm">
          You will lose access, and your feedback will stop counting.
          <Button variant="danger" disabled={busy} onClick={leave}>
            Leave this radar
          </Button>
          <Button variant="ghost" disabled={busy} onClick={() => setLeaving(false)}>
            Stay
          </Button>
        </p>
      ) : (
        <Button variant="ghost" onClick={() => setLeaving(true)}>
          Leave…
        </Button>
      )}
      <ErrorNote error={actionError} />
    </Card>
  );
}
