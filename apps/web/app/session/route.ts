/** Sign in with a user's API token (checked against the API, then kept in an HttpOnly cookie), and sign out. */
import { NextResponse, type NextRequest } from "next/server";
import { API, SESSION_COOKIE } from "@/lib/session";

const cookie = (req: NextRequest, value: string, maxAge: number) => ({
  name: SESSION_COOKIE,
  value,
  maxAge,
  httpOnly: true,
  sameSite: "strict" as const,
  secure: (req.headers.get("x-forwarded-proto") ?? req.nextUrl.protocol).startsWith("https"),
  path: "/",
});

export async function POST(req: NextRequest): Promise<Response> {
  const token = ((await req.json().catch(() => null)) as { token?: unknown } | null)?.token;
  if (typeof token !== "string" || !/^[\x21-\x7e]{1,200}$/.test(token)) {
    return NextResponse.json({ detail: "Enter your token." }, { status: 422 });
  }
  let res: Response;
  try {
    res = await fetch(`${API}/api/v1/me`, { headers: { authorization: `Bearer ${token}` }, cache: "no-store" });
  } catch {
    return NextResponse.json({ detail: `The CAROUSEL API is not reachable at ${API}.` }, { status: 502 });
  }
  if (!res.ok) {
    return NextResponse.json(
      { detail: res.status === 401 ? "That token isn't valid, or was revoked." : "The CAROUSEL API could not check the token." },
      { status: res.status === 401 ? 401 : 502 },
    );
  }
  const out = NextResponse.json(await res.json());
  out.cookies.set(cookie(req, token, 60 * 60 * 24 * 90));
  return out;
}

export async function DELETE(req: NextRequest): Promise<Response> {
  const out = NextResponse.json({ signed_out: true });
  out.cookies.set(cookie(req, "", 0));
  return out;
}
