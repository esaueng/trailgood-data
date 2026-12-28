// Copies what this project publishes on GitHub to the storage behind data.trailgood.app, where the TrailGood app gets it.
//
// Every few minutes it looks at the signed index of each release. When there is a newer one, the files that it names go up
// first, each checked against its size and SHA-256, and then the index is replaced, in one step. So a phone always finds what
// its index names, and when GitHub or a source is down, everything that was there stays. Nothing here answers requests, and it
// holds no secret: it reads what is public, and the storage is bound to it.

import { PUBLIC_KEYS } from "./keys.js";

const FROM = "https://github.com/esaueng/trailgood-data/releases/download";
const HOUR = 3600e3;
const LARGEST_INDEX = 1_000_000;
const NAME = /^[a-z]+(?:-[a-z]+)*-([0-9a-f]{16})\.(json\.gz|pmtiles|txt|grid)$/;
const TYPES = {
  "json.gz": "application/gzip",
  pmtiles: "application/vnd.pmtiles",
  txt: "text/plain; charset=utf-8",
  grid: "application/octet-stream",
};

// `kept` is how long a file stays after the last index that named it was replaced. A phone may go on with an index of the
// trails for 14 days. After a long outage the weather is an index without files: what was there is too old to go by.
export const PLACES = [
  { tag: "app-files", index: "index-1.json", kind: undefined, kept: (14 * 24 + 1) * HOUR, mayBeEmpty: false },
  { tag: "weather", index: "weather-1.json", kind: "weather", kept: 24 * HOUR, mayBeEmpty: true },
];
// A file that no index names yet can belong to an edition that is on its way.
const UNDER_WAY = 24 * HOUR;

const bytes = (base64) => Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
const digest = async (text) =>
  Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text))), (b) => b.toString(16).padStart(2, "0")).join("");

/** The payload of an index, only if a key that we know signed exactly these bytes. */
export async function open(text, place, keys = PUBLIC_KEYS) {
  const outer = JSON.parse(text);
  const payload = bytes(outer.payload);
  for (const { key, ed25519 } of outer.signatures) {
    if (!Object.hasOwn(keys, key)) continue;
    const known = await crypto.subtle.importKey("raw", bytes(keys[key]), { name: "Ed25519" }, false, ["verify"]);
    if (!(await crypto.subtle.verify("Ed25519", known, bytes(ed25519), payload))) continue;
    const body = JSON.parse(new TextDecoder().decode(payload));
    if (body.format !== 1 || body.kind !== place.kind || !Number.isSafeInteger(body.edition)) {
      throw new Error(`${place.tag}: not an index of this kind`);
    }
    return body;
  }
  throw new Error(`${place.tag}: no known key signed this index`);
}

/** Every file that an index names, wherever in it, so that a new kind of file needs no change here. */
export function files(body, mayBeEmpty = false) {
  const found = new Map();
  const look = (value) => {
    if (value === null || typeof value !== "object") return;
    if ("sha256" in value) {
      const { name, bytes: size, sha256 } = value;
      const parts = NAME.exec(name);
      if (!parts || !/^[0-9a-f]{64}$/.test(sha256) || !sha256.startsWith(parts[1]) || !Number.isSafeInteger(size) || size < 1) {
        throw new Error("The index names a file in a way that is not known");
      }
      found.set(name, { name, size, sha256, type: TYPES[parts[2]] });
    } else {
      Object.values(value).forEach(look);
    }
  };
  look(body);
  if (!found.size && !mayBeEmpty) throw new Error("The index names no files");
  return found;
}

async function get(url) {
  const answer = await fetch(url, { headers: { "User-Agent": "trailgood-mirror" }, cache: "no-store" });
  if (answer.status !== 200) {
    await answer.body?.cancel();
    throw new Error(`${url}: HTTP ${answer.status}`);
  }
  return answer;
}

/** Copies one file. The storage refuses it when its SHA-256 is another. */
async function copy(bucket, place, file) {
  const key = `${place.tag}/${file.name}`;
  const answer = await get(`${FROM}/${key}`);
  if (Number(answer.headers.get("Content-Length")) !== file.size) {
    await answer.body.cancel();
    throw new Error(`${key}: not the size that the index says`);
  }
  await bucket.put(key, answer.body, {
    sha256: file.sha256,
    // What has this name never changes.
    httpMetadata: { contentType: file.type, cacheControl: "public, max-age=31536000, immutable" },
  });
  return file.size;
}

async function all(bucket, prefix) {
  const found = [];
  let page;
  do {
    page = await bucket.list({ prefix, cursor: page?.cursor });
    found.push(...page.objects);
  } while (page.truncated);
  return found;
}

/** Deletes what no index names that was in use lately. When any of those indexes can't be read, nothing is deleted. */
export async function tidy(bucket, place, keys, now) {
  const past = `${place.tag}/past/`;
  const old = (object, age) => now - object.uploaded.getTime() > age;
  const named = new Set();
  const keep = async (key) => {
    const text = await (await bucket.get(key)).text();
    for (const name of files(await open(text, place, keys), place.mayBeEmpty).keys()) named.add(`${place.tag}/${name}`);
  };
  // The live index before the list. Another run puts its copy of an index up before it replaces it, so whichever one is live
  // here, the one before it is in the list. The other way round it could be in neither.
  await keep(`${place.tag}/${place.index}`);
  const objects = await all(bucket, `${place.tag}/`);
  for (const o of objects) if (o.key.startsWith(past) && !old(o, place.kept)) await keep(o.key);
  const gone = objects.filter((o) =>
    o.key.startsWith(past) ? old(o, place.kept) : NAME.test(o.key.slice(place.tag.length + 1)) && !named.has(o.key) && old(o, UNDER_WAY),
  );
  for (let i = 0; i < gone.length; i += 1000) await bucket.delete(gone.slice(i, i + 1000).map((o) => o.key));
  return gone.length;
}

/** Brings one place up to date. Says what it did, or nothing when there was nothing to do. */
export async function mirror(bucket, place, { keys = PUBLIC_KEYS, now = Date.now() } = {}) {
  const key = `${place.tag}/${place.index}`;
  const text = await (await get(`${FROM}/${key}`)).text();
  if (text.length > LARGEST_INDEX) throw new Error(`${key}: too large`);
  const body = await open(text, place, keys);
  const live = await bucket.get(key);
  const last = await live?.text();
  if (last !== undefined && text !== last) {
    const before = await open(last, place, keys);
    // GitHub can answer with an older copy. Phones refuse to go back too.
    if (body.edition <= before.edition) return `${key}: ${body.edition} is not newer than ${before.edition}`;
  }

  // Also when the index is the same: whatever went missing comes back.
  const there = new Map((await all(bucket, `${place.tag}/`)).map((o) => [o.key, o.size]));
  const missing = [...files(body, place.mayBeEmpty).values()].filter((file) => there.get(`${place.tag}/${file.name}`) !== file.size);
  let copied = 0;
  // Three at a time. The first error ends it: what has arrived stays, and the next run goes on from there.
  await Promise.all(
    Array.from({ length: 3 }, async () => {
      for (let file = missing.shift(); file; file = missing.shift()) copied += await copy(bucket, place, file);
    }),
  );
  const megabytes = `${(copied / 1e6).toFixed(1)} MB copied`;
  if (text === last) return copied ? `${key}: files were missing, ${megabytes}` : undefined;

  // The time at which this copy goes up is when its index was replaced, which is what `tidy` goes by.
  if (last !== undefined) await bucket.put(`${place.tag}/past/${await digest(last)}.json`, last);
  const put = await bucket.put(key, text, {
    // Two runs can overlap. Only one that saw what is there now may replace it.
    onlyIf: new Headers(live ? { "If-Match": live.httpEtag } : { "If-None-Match": "*" }),
    httpMetadata: { contentType: "application/json", cacheControl: "no-cache" },
  });
  if (!put) return `${key}: another run was faster`;
  const gone = await tidy(bucket, place, keys, now);
  return `${key}: edition ${body.edition} is out, ${megabytes}, ${gone} old files deleted`;
}

export default {
  async scheduled(_controller, env) {
    // One of them must not hold up the other.
    const results = await Promise.allSettled(PLACES.map((place) => mirror(env.FILES, place)));
    for (const { value } of results) if (value) console.log(value);
    const errors = results.filter((r) => r.status === "rejected").map((r) => r.reason);
    if (errors.length) throw new AggregateError(errors, errors.map((e) => e.message).join("; "));
  },
};
