// shorten.js — Client helper for boxC link shortener (/s/)
// Content-addressed: identical URLs always return the same 6-char short link.

const cache = new Map();

function getEndpoint() {
  if (typeof location !== "undefined" && /(^|\.)xn--peek-h6a\.com$/i.test(location.hostname)) {
    return "/s/";
  }
  return "https://xn--peek-h6a.com/s/";
}

export function getCachedShortUrl(longUrl) {
  return cache.get(longUrl) || null;
}

export async function shortenUrl(longUrl) {
  if (!longUrl || !/^https?:\/\//i.test(longUrl)) return longUrl;
  if (cache.has(longUrl)) return cache.get(longUrl);

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 3500);
  try {
    const res = await fetch(getEndpoint(), {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ url: longUrl }),
      signal: ctrl.signal
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (data && typeof data.short === "string" && data.short.startsWith("http")) {
      cache.set(longUrl, data.short);
      return data.short;
    }
    throw new Error("invalid shortener response");
  } finally {
    clearTimeout(timer);
  }
}
