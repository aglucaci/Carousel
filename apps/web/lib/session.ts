/** The signed-in user's API token, kept where page scripts can't read it (server side only). */
export const SESSION_COOKIE = "carousel_token";
export const API = (process.env.CAROUSEL_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
