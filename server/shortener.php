<?php
declare(strict_types=1);

// boxC zero-bloat content-addressed link shortener (/s/)
// Storage: /var/lib/shortener/data/<c0c1>/<code>.url

const DATA_DIR   = '/var/lib/shortener/data';
const RL_DIR     = '/tmp/shortener_rl';
const SHORT_HOST = 'https://xn--peek-h6a.com/s/';
const DISPLAY_HOST = 'https://pešek.com/s/';
const MAX_URL_LEN = 16384;
const RL_MAX_PER_MIN = 60;
const BASE62 = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ';

// Always emit CORP header so COEP: require-corp pages (/sc/, /sc/dj/) can fetch freely
header('Cross-Origin-Resource-Policy: cross-origin');

// Selective CORS for fleet & GitHub Pages origins
$origin = $_SERVER['HTTP_ORIGIN'] ?? '';
if ($origin !== '' && preg_match('#^https?://(([a-z0-9-]+\.)*xn--peek-h6a\.com|k0f\.github\.io|localhost(:\d+)?|127\.0\.0\.1(:\d+)?)$#i', $origin)) {
    header('Access-Control-Allow-Origin: ' . $origin);
    header('Vary: Origin');
    header('Access-Control-Allow-Methods: GET, POST, OPTIONS');
    header('Access-Control-Allow-Headers: Content-Type, Accept');
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
if ($method === 'OPTIONS') {
    http_response_code(204);
    exit;
}

function base62_from_hash(string $rawHash, int $len): string {
    $out = '';
    $n = strlen($rawHash);
    for ($i = 0; $i < $len; $i++) {
        $b = ord($rawHash[$i % $n]);
        $out .= BASE62[$b % 62];
    }
    return $out;
}

function code_path(string $code): string {
    return DATA_DIR . '/' . substr($code, 0, 2) . '/' . $code . '.url';
}

function check_rate_limit(): bool {
    if (!is_dir(RL_DIR)) @mkdir(RL_DIR, 0700, true);
    $ip = $_SERVER['REMOTE_ADDR'] ?? 'unknown';
    $bucket = RL_DIR . '/' . hash('sha256', $ip . ':' . date('YmdHi'));
    $cnt = is_file($bucket) ? (int)@file_get_contents($bucket) : 0;
    if ($cnt >= RL_MAX_PER_MIN) return false;
    @file_put_contents($bucket, (string)($cnt + 1), LOCK_EX);
    // Occasional lazy cleanup of stale minute files
    if (random_int(0, 49) === 0) {
        $now = time();
        foreach (glob(RL_DIR . '/*') ?: [] as $f) {
            if ($now - @filemtime($f) > 180) @unlink($f);
        }
    }
    return true;
}

function json_error(int $status, string $msg): never {
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['error' => $msg], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

function store_url(string $url): string {
    if (!is_dir(DATA_DIR) && !@mkdir(DATA_DIR, 0750, true)) {
        json_error(500, 'storage unavailable');
    }
    $rawHash = hash('sha256', $url, true);
    for ($len = 6; $len <= 12; $len++) {
        $code = base62_from_hash($rawHash, $len);
        $path = code_path($code);
        if (is_file($path)) {
            $existing = @file_get_contents($path);
            if ($existing === $url) {
                return $code;
            }
            continue; // collision with different URL -> extend length
        }
        $sub = dirname($path);
        if (!is_dir($sub)) @mkdir($sub, 0750, true);
        $tmp = $sub . '/.' . $code . '.' . bin2hex(random_bytes(4));
        if (@file_put_contents($tmp, $url) === false) {
            json_error(500, 'write failed');
        }
        if (!@rename($tmp, $path)) {
            @unlink($tmp);
            json_error(500, 'commit failed');
        }
        return $code;
    }
    json_error(500, 'could not allocate code');
}

// Parse path after /s/
$reqUri = $_SERVER['REQUEST_URI'] ?? '/s/';
$reqPath = parse_url($reqUri, PHP_URL_PATH) ?: '/s/';
$slug = '';
if (preg_match('#^/s/([^/?\#]+)#', $reqPath, $m)) {
    $slug = $m[1];
}

// POST /s/ -> create short link
if ($method === 'POST') {
    if (!check_rate_limit()) {
        json_error(429, 'rate limit exceeded');
    }

    $url = '';
    $ct = strtolower($_SERVER['CONTENT_TYPE'] ?? '');
    $raw = file_get_contents('php://input') ?: '';

    if (str_contains($ct, 'application/json')) {
        $data = json_decode($raw, true);
        if (is_array($data) && is_string($data['url'] ?? null)) {
            $url = trim($data['url']);
        }
    } elseif (isset($_POST['url']) && is_string($_POST['url'])) {
        $url = trim($_POST['url']);
    } elseif ($raw !== '') {
        parse_str($raw, $parsed);
        if (isset($parsed['url']) && is_string($parsed['url'])) {
            $url = trim($parsed['url']);
        } else {
            $url = trim($raw);
        }
    }

    if ($url === '') json_error(400, 'missing url');
    if (strlen($url) > MAX_URL_LEN) json_error(413, 'url too long (max 16384 bytes)');
    if (preg_match('/[\r\n\x00]/', $url)) json_error(400, 'invalid characters in url');
    if (!preg_match('#^https?://[^\s]+$#i', $url)) {
        json_error(400, 'only http:// and https:// URLs are allowed');
    }

    $code = store_url($url);
    $shortUrl = SHORT_HOST . $code;
    $displayUrl = DISPLAY_HOST . $code;

    $accept = strtolower($_SERVER['HTTP_ACCEPT'] ?? '');
    if (str_contains($accept, 'text/plain') && !str_contains($accept, 'application/json')) {
        header('Content-Type: text/plain; charset=utf-8');
        echo $shortUrl . "\n";
        exit;
    }

    header('Content-Type: application/json; charset=utf-8');
    echo json_encode([
        'code'    => $code,
        'short'   => $shortUrl,
        'display' => $displayUrl,
        'url'     => $url,
    ], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

// GET/HEAD /s/<code> -> 302 redirect
if (($method === 'GET' || $method === 'HEAD') && $slug !== '' && $slug !== 'index.php') {
    if (!preg_match('/^[0-9a-zA-Z]{4,16}$/', $slug)) {
        http_response_code(404);
        header('Content-Type: text/plain; charset=utf-8');
        echo "not found\n";
        exit;
    }
    $path = code_path($slug);
    if (!is_file($path)) {
        http_response_code(404);
        header('Content-Type: text/plain; charset=utf-8');
        echo "short link not found\n";
        exit;
    }
    $target = trim((string)@file_get_contents($path));
    if (!preg_match('#^https?://#i', $target)) {
        http_response_code(500);
        exit;
    }
    header('Cache-Control: public, max-age=86400');
    header('Location: ' . $target, true, 302);
    exit;
}

// GET /s/ -> minimalist small-web UI
header('Content-Type: text/html; charset=utf-8');
?><!doctype html>
<html lang="cs">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>pešek.com/s/ — link shortener</title>
<style>
  :root { color-scheme: dark; }
  body { background:#0b0b0c; color:#e6e6e2; font:14px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; margin:0; padding:24px; max-width:640px; }
  h1 { font-size:16px; margin:0 0 12px; letter-spacing:0.06em; text-transform:uppercase; }
  p { color:#9a9a94; margin:0 0 16px; }
  form { display:flex; gap:8px; flex-wrap:wrap; }
  input[type=url] { flex:1 1 320px; background:#141416; color:#f2f2ee; border:1px solid #38383c; padding:8px 10px; font:inherit; }
  button { background:#f2f2ee; color:#0b0b0c; border:1px solid #f2f2ee; padding:8px 14px; font:inherit; cursor:pointer; font-weight:700; }
  button:hover { background:#ffcc00; border-color:#ffcc00; }
  #out { margin-top:16px; padding:12px; border:1px solid #38383c; background:#111113; display:none; word-break:break-all; }
  a { color:#ffcc00; }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-top:8px; }
</style>
</head>
<body>
<h1>pešek.com / s — link shortener</h1>
<p>Lokální zkracovač na boxC pro dlouhé <code>/sc/dj/#set=</code> a <code>/sc/#code=</code> odkazy.</p>
<form id="f">
  <input id="u" type="url" required placeholder="https://xn--krytof-dkb.xn--peek-h6a.com/sc/dj/#set=..." autocomplete="off">
  <button type="submit">zkrátit</button>
</form>
<div id="out"></div>
<script>
const f = document.getElementById('f'), u = document.getElementById('u'), out = document.getElementById('out');
f.addEventListener('submit', async (e) => {
  e.preventDefault();
  out.style.display = 'block';
  out.textContent = 'zkracuji...';
  try {
    const r = await fetch('/s/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: u.value.trim() })
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
    out.innerHTML = `<div><a href="${d.short}" target="_blank" rel="noopener">${d.short}</a></div>
      <div class="row"><button id="cp" type="button">kopírovat</button><span style="color:#9a9a94">${d.short.length} znaků (z ${d.url.length})</span></div>`;
    document.getElementById('cp').onclick = async () => {
      try { await navigator.clipboard.writeText(d.short); document.getElementById('cp').textContent = 'zkopírováno ✓'; } catch {}
    };
  } catch (err) {
    out.textContent = 'chyba: ' + err.message;
  }
});
</script>
</body>
</html>
