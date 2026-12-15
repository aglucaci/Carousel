/**
 * Same-origin proxy to the CAROUSEL API (CAROUSEL_API_URL, default http://127.0.0.1:8000).
 *
 * On a server with users, the signed-in user's token (an HttpOnly cookie set by
 * /session) goes with every request, and the API decides what they may see.
 *
 * Without users, CAROUSEL_API_TOKEN is added here, server side, to writes; the
 * browser never sees it. Anyone who can reach this web app can then write
 * through it, so put it behind your own access control when it is not local.
 */
import type { NextRequest } from "next/server";
import { API, SESSION_COOKIE } from "@/lib/session";

async function forward(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }): Promise<Response> {
  const { path } = await ctx.params;
  const url = `${API}/api/v1/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;
  const headers: Record<string, string> = { accept: "application/json" };
  const user = req.cookies.get(SESSION_COOKIE)?.value;
  const token = user ?? (req.method === "GET" ? undefined : process.env.CAROUSEL_API_TOKEN);
  if (token) headers.authorization = `Bearer ${token}`;
  let body: string | undefined;
  if (req.method !== "GET") {
    body = await req.text();
    headers["content-type"] = "application/json";
  }
  try {
    const res = await fetch(url, { method: req.method, headers, body, cache: "no-store" });
    const out: Record<string, string> = { "content-type": res.headers.get("content-type") ?? "application/json" };
    const disposition = res.headers.get("content-disposition"); // names a downloaded citation file
    if (disposition) out["content-disposition"] = disposition;
    return new Response(await res.text(), { status: res.status, headers: out });
  } catch {
    return Response.json({ detail: `The CAROUSEL API is not reachable at ${API}.` }, { status: 502 });
  }
}

export const GET = forward;
export const POST = forward;
export const PATCH = forward;
export const PUT = forward;
export const DELETE = forward;
export const dynamic = "force-dynamic";
