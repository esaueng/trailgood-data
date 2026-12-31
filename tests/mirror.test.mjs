// The copy job for data.trailgood.app, with a made-up GitHub and made-up storage: node --test tests/mirror.test.mjs

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { beforeEach, test } from "node:test";

import { PUBLIC_KEYS } from "../cloudflare/keys.js";
import job, { PLACES, files, mirror, open, tidy } from "../cloudflare/mirror.js";

const [TRAILS, WEATHER] = PLACES;
const HOUR = 3600e3;
const DAY = 24 * HOUR;
const START = Date.parse("2027-01-01T00:00:00Z");
const base64 = (data) => Buffer.from(data).toString("base64");
const sha256 = (data) => createHash("sha256").update(data).digest("hex");

const pair = await crypto.subtle.generateKey("Ed25519", true, ["sign", "verify"]);
const other = await crypto.subtle.generateKey("Ed25519", true, ["sign", "verify"]);
const keys = { "test-1": base64(await crypto.subtle.exportKey("raw", pair.publicKey)) };

const realFetch = globalThis.fetch;
let now, github, asked, storage, broken;

/** Storage that keeps to the parts of R2 that the job uses. */
const bucket = {
  async list({ prefix, cursor }) {
    const found = [...storage.values()].filter((o) => o.key.startsWith(prefix)).sort((a, b) => (a.key < b.key ? -1 : 1));
    const from = Number(cursor ?? 0);
    const truncated = from + 2 < found.length; // small pages, so that nothing forgets to turn them
    return { objects: found.slice(from, from + 2), truncated, cursor: truncated ? String(from + 2) : undefined };
  },
  async get(key) {
    const object = storage.get(key);
    return object ? { ...object, text: async () => object.data.toString() } : null;
  },
  async put(key, value, { sha256: sum, onlyIf, httpMetadata } = {}) {
    const data = Buffer.from(await new Response(value).arrayBuffer());
    if (broken?.(key)) throw new Error("The storage is down");
    if (sum && sha256(data) !== sum) throw new Error("The SHA-256 is another");
    const there = storage.get(key);
    if (onlyIf?.get("If-Match") && onlyIf.get("If-Match") !== there?.httpEtag) return null;
    if (onlyIf?.get("If-None-Match") === "*" && there) return null;
    const object = { key, data, size: data.length, httpEtag: `"${sha256(data)}"`, uploaded: new Date(now), httpMetadata };
    storage.set(key, object);
    return object;
  },
  async delete(names) {
    for (const name of names) storage.delete(name);
  },
};

function file(stem, ending, content) {
  const sum = sha256(content);
  return { data: Buffer.from(content), about: { name: `${stem}-${sum.slice(0, 16)}.${ending}`, bytes: Buffer.byteLength(content), sha256: sum } };
}

async function sign(body, by = pair, key = "test-1") {
  const payload = Buffer.from(JSON.stringify(body));
  const signature = await crypto.subtle.sign("Ed25519", by.privateKey, payload);
  return JSON.stringify({ payload: base64(payload), signatures: [{ key, ed25519: base64(signature) }] });
}

/** Puts an edition of the trails on GitHub, and gives the names of its files. */
async function publish(edition, { closures = `closures ${edition}`, map = "map", ...more } = {}) {
  const all = {
    closures: file("closures", "json.gz", closures),
    overview: file("overview", "pmtiles", "overview"),
    basemap: file("basemap-east-side", "pmtiles", map),
    // A kind that came later, which nothing here knows.
    contours: file("contours-east-side", "pmtiles", "lines"),
  };
  const { closures: c, overview: o, basemap: b, contours: l } = all;
  const body = { format: 1, edition, closures: c.about, overview: o.about, regions: [{ id: "east-side", basemap: b.about, contours: l.about }], ...more };
  for (const { about, data } of Object.values(all)) github.set(`app-files/${about.name}`, data);
  github.set("app-files/index-1.json", Buffer.from(await sign(body)));
  return Object.fromEntries(Object.entries(all).map(([kind, { about }]) => [kind, `app-files/${about.name}`]));
}

const run = (place = TRAILS) => mirror(bucket, place, { keys, now });
const live = () => storage.get("app-files/index-1.json")?.data.toString();
const onGitHub = () => github.get("app-files/index-1.json").toString();
const copies = () => [...storage.keys()].filter((key) => key.startsWith("app-files/past/"));

beforeEach(() => {
  [now, github, asked, storage, broken] = [START, new Map(), [], new Map(), undefined];
  globalThis.fetch = async (url) => {
    const key = url.replace("https://github.com/esaueng/trailgood-data/releases/download/", "");
    assert.notEqual(key, url, "only this project's releases");
    asked.push(key);
    const data = github.get(key);
    return data ? new Response(data, { headers: { "Content-Length": String(data.length) } }) : new Response("Not Found", { status: 404 });
  };
});

test("the first edition: files first, then the index", async () => {
  const names = await publish(1);
  const order = [];
  broken = (key) => void order.push(key);
  assert.match(await run(), /edition 1 is out/);
  assert.deepEqual(new Set(order.slice(0, 4)), new Set(Object.values(names)));
  assert.equal(order.at(-1), "app-files/index-1.json");
  assert.equal(live(), onGitHub());
  assert.deepEqual(storage.get(names.closures).httpMetadata, {
    contentType: "application/gzip",
    cacheControl: "public, max-age=31536000, immutable",
  });
  assert.equal(storage.get("app-files/index-1.json").httpMetadata.cacheControl, "no-cache");
});

test("nothing new: only the index is asked for", async () => {
  await publish(1);
  await run();
  asked = [];
  assert.equal(await run(), undefined);
  assert.deepEqual(asked, ["app-files/index-1.json"]);
});

test("a new edition copies only what is new", async () => {
  await publish(1);
  await run();
  const names = await publish(2);
  asked = [];
  now += HOUR;
  await run();
  assert.deepEqual(asked, ["app-files/index-1.json", names.closures]);
  assert.equal(live(), onGitHub());
  assert.equal(copies().length, 1);
});

test("when a file fails, phones keep the edition that they have, and the next run goes on", async () => {
  await publish(1);
  await run();
  const before = live();
  const names = await publish(2, { map: "new map" });
  const map = github.get(names.basemap);
  github.delete(names.basemap);
  await assert.rejects(run(), /HTTP 404/);
  assert.equal(live(), before);
  github.set(names.basemap, Buffer.from("bad map")); // the same size
  await assert.rejects(run(), /SHA-256/);
  github.set(names.basemap, Buffer.from("half"));
  await assert.rejects(run(), /not the size/);
  assert.equal(live(), before);
  github.set(names.basemap, map);
  assert.match(await run(), /edition 2 is out/);
  assert.equal(live(), onGitHub());
});

test("only an index that we signed, of the right kind, and never an older one", async () => {
  await publish(5);
  await run();
  const before = live();
  const names = { closures: file("closures", "json.gz", "x").about };
  for (const [text, problem] of [
    [await sign({ format: 1, edition: 6, ...names }, other), /no known key/],
    [await sign({ format: 1, edition: 6, ...names }, pair, "toString"), /no known key/],
    [await sign({ format: 1, edition: 6, kind: "weather", ...names }), /not an index of this kind/],
    [await sign({ format: 2, edition: 6, ...names }), /not an index of this kind/],
    [await sign({ format: 1, edition: "6", ...names }), /not an index of this kind/],
    [await sign({ format: 1, edition: 6 }), /names no files/],
    ["Not Found", /JSON/],
  ]) {
    github.set("app-files/index-1.json", Buffer.from(text));
    await assert.rejects(run(), problem);
  }
  await publish(4);
  assert.match(await run(), /4 is not newer than 5/);
  assert.equal(live(), before);
});

test("a name can't lead anywhere else", () => {
  const good = file("closures", "json.gz", "x").about;
  assert.equal(files({ a: [{ b: good }] }).size, 1);
  for (const wrong of [{ name: `../${good.name}` }, { name: "index-1.json" }, { sha256: "0".repeat(64) }, { bytes: 0 }, { bytes: "1" }]) {
    assert.throws(() => files({ closures: { ...good, ...wrong } }), /not known/);
  }
});

test("maps for the watch, of a region and of the state, are copied like any other file, and stay as long", async () => {
  const [small, state] = [file("watch-east-side", "pmtiles", "small map"), file("watch", "pmtiles", "the state")];
  const names = [small, state].map(({ about }) => `app-files/${about.name}`);
  [small, state].forEach(({ data }, i) => github.set(names[i], data));
  await publish(1, { watch: state.about, regions: [{ id: "east-side", watch: small.about }] });
  assert.match(await run(), /edition 1 is out/);
  names.forEach((name, i) => assert.deepEqual(storage.get(name).data, [small, state][i].data));
  assert.equal(storage.get(names[1]).httpMetadata.contentType, "application/vnd.pmtiles");
  now += DAY;
  await publish(2); // an index without them
  assert.match(await run(), /edition 2 is out/);
  assert.ok(names.every((name) => storage.has(name)));
  now += 15 * DAY;
  await publish(3);
  await run();
  assert.ok(!names.some((name) => storage.has(name)));
});

test("a file stays for 14 days after the last index that named it was replaced", async () => {
  const first = await publish(1);
  await run();
  now += 30 * DAY; // live all that time
  await publish(2);
  await run();
  now += 14 * DAY;
  const third = await publish(3);
  await run();
  assert.ok(storage.has(first.closures));
  now += 2 * HOUR;
  await publish(4);
  assert.match(await run(), /1 old files deleted|2 old files deleted/);
  assert.ok(!storage.has(first.closures));
  assert.ok(storage.has(third.closures) && storage.has(third.basemap) && storage.has(third.contours) && storage.has(third.overview));
  assert.equal(copies().length, 2); // of 2 and 3
});

test("nothing is deleted that is on its way, that isn't ours, or when an index can't be read", async () => {
  await publish(1);
  await run();
  await bucket.put("app-files/README.txt", "by hand");
  now += 20 * DAY;
  const { about } = file("trails-east-side", "json.gz", "of the next edition");
  await bucket.put(`app-files/${about.name}`, "of the next edition");
  const second = await publish(2);
  await run();
  assert.ok(storage.has(`app-files/${about.name}`) && storage.has("app-files/README.txt"));
  now += DAY;
  await bucket.put(`app-files/past/${"0".repeat(64)}.json`, "broken");
  now += 10 * DAY;
  await publish(3);
  await assert.rejects(run());
  assert.ok(storage.has(second.closures) && storage.has(`app-files/${about.name}`));
  assert.equal(live(), onGitHub());
});

test("what went missing comes back", async () => {
  const names = await publish(1);
  await run();
  storage.delete(names.overview);
  assert.match(await run(), /files were missing/);
  assert.ok(storage.has(names.overview));
});

test("of two runs at the same time, the slower one doesn't replace a newer index", async () => {
  await publish(1);
  await run();
  await publish(2);
  let newest;
  broken = (key) => {
    // While this run copies, another one gets a newer edition out.
    if (newest || !key.startsWith("app-files/closures-")) return;
    newest = "of edition 3";
    storage.set("app-files/index-1.json", { ...storage.get("app-files/index-1.json"), data: Buffer.from(newest), httpEtag: '"3"' });
  };
  assert.match(await run(), /another run was faster/);
  assert.equal(live(), newest);
});

test("an edition that another run replaces during the cleanup keeps its files", async () => {
  await publish(1);
  await run();
  now += 3 * DAY;
  const second = await publish(2);
  await run();
  now += 3 * DAY;
  const third = await sign({ format: 1, edition: 3, closures: file("closures", "json.gz", "closures 3").about });
  // Whatever this run does first with the storage in its cleanup, the other one is done right after it.
  for (const step of ["get", "list"]) {
    const saved = new Map(storage);
    const real = bucket[step];
    let other = false;
    bucket[step] = async (...args) => {
      const answer = await real(...args);
      if (!other) {
        other = true;
        const last = live();
        await bucket.put(`app-files/past/${sha256(last)}.json`, last);
        await bucket.put("app-files/index-1.json", third);
      }
      return answer;
    };
    await tidy(bucket, TRAILS, keys, now);
    bucket[step] = real;
    assert.ok(other && storage.has(second.closures) && storage.has(second.basemap), step);
    storage = saved;
  }
});

test("the weather can be an edition without files, and the trails can't", async () => {
  const none = { format: 1, kind: "weather", edition: 8, forecast: null, rain: null, alerts: null };
  github.set("weather/weather-1.json", Buffer.from(await sign(none)));
  assert.match(await run(WEATHER), /edition 8 is out/);
  github.set("weather/weather-1.json", Buffer.from(await sign({ ...none, edition: 9 })));
  assert.match(await run(WEATHER), /edition 9 is out/);
});

test("the weather, and one that fails doesn't hold up the other", async () => {
  const rain = file("rain", "grid", "rain");
  const body = { format: 1, kind: "weather", edition: 7, forecast: null, rain: { file: rain.about, made: 5 }, alerts: null };
  github.set(`weather/${rain.about.name}`, rain.data);
  github.set("weather/weather-1.json", Buffer.from(await sign(body)));
  assert.match(await run(WEATHER), /edition 7 is out/);
  assert.ok(storage.has(`weather/${rain.about.name}`));
  await assert.rejects(run(TRAILS), /HTTP 404/);
  // Both are tried with the real key, which signed neither.
  await publish(1);
  await assert.rejects(job.scheduled({}, { FILES: bucket }), (error) => error.errors.length === 2);
});

test("it knows the keys in keys/, and nothing else", () => {
  const known = Object.fromEntries(readdirSync("keys").map((name) => [name.replace(".pub", ""), readFileSync(`keys/${name}`, "utf8").trim()]));
  assert.deepEqual({ ...PUBLIC_KEYS }, known);
});

test("it reads what is published now", { skip: !process.env.LIVE }, async () => {
  for (const place of PLACES) {
    const answer = await (await realFetch(`https://github.com/esaueng/trailgood-data/releases/download/${place.tag}/${place.index}`)).text();
    assert.ok(files(await open(answer, place)).size >= 1);
  }
});
