// Secure-transfer guard matching integrity-console/console/src/config.ts.
// Upgrades non-loopback http:// URLs to https:// so credentials/cookies are
// never transmitted in plaintext while keeping loopback http for local dev.
export function secureServiceUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed || trimmed.startsWith("/")) return trimmed.replace(/\/+$/, "");
  try {
    const url = new URL(trimmed);
    const loopback = ["localhost", "127.0.0.1", "::1"].includes(url.hostname);
    if (url.protocol === "http:" && !loopback) url.protocol = "https:";
    if (url.protocol !== "http:" && url.protocol !== "https:") return "";
    return url.toString().replace(/\/+$/, "");
  } catch {
    return trimmed.replace(/\/+$/, "");
  }
}

export const CORTEX_API_URL = secureServiceUrl(
  (import.meta.env.VITE_CORTEX_API_URL as string | undefined) || ""
);

export function apiUrl(path: string): string {
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  return CORTEX_API_URL ? `${CORTEX_API_URL}${cleanPath}` : cleanPath;
}
