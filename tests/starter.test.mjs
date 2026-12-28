// The job that starts the others on time, with a made-up GitHub: node --test tests/starter.test.mjs

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, test } from "node:test";

import starter, { JOBS, start } from "../cloudflare/starter.js";

const KEY = "github_pat_made_up";
const realFetch = globalThis.fetch;
let asked, answers;

beforeEach(() => {
  asked = [];
  answers = [];
  globalThis.fetch = async (url, options) => {
    asked.push({ url, ...options });
    const answer = answers.shift() ?? 204;
    if (answer instanceof Error) throw answer;
    return new Response(null, { status: answer });
  };
});
afterEach(() => (globalThis.fetch = realFetch));

test("each time in the settings starts a job that is there and can be started", async () => {
  const text = readFileSync(new URL("../cloudflare/starter.jsonc", import.meta.url), "utf8");
  const { triggers, workers_dev, preview_urls } = JSON.parse(text.replace(/^\s*\/\/.*$/gm, ""));
  assert.deepEqual([...triggers.crons].sort(), Object.keys(JOBS).sort());
  assert.deepEqual([workers_dev, preview_urls], [false, false]);
  for (const cron of triggers.crons) {
    await starter.scheduled({ cron }, { GITHUB_KEY: KEY });
    const job = readFileSync(new URL(`../.github/workflows/${JOBS[cron]}`, import.meta.url), "utf8");
    assert.match(job, /^ {2}workflow_dispatch:/m);
  }
  assert.deepEqual(asked.map((a) => a.url.split("/").slice(-2)[0]).sort(), ["daily.yml", "weather.yml"]);
});

test("it asks for the main branch, sends the key to GitHub only and follows no redirect", async () => {
  await start("weather.yml", KEY, []);
  const [{ url, method, headers, body, redirect }] = asked;
  assert.equal(url, "https://api.github.com/repos/esaueng/trailgood-data/actions/workflows/weather.yml/dispatches");
  assert.deepEqual([method, redirect, JSON.parse(body)], ["POST", "manual", { ref: "main" }]);
  assert.equal(headers.Authorization, `Bearer ${KEY}`);
  answers = [307];
  await assert.rejects(start("weather.yml", KEY, [0, 0]), /answered 307/);
  assert.equal(asked.length, 2);
});

test("it tries again when GitHub is down for a moment", async () => {
  answers = [502, new TypeError("no network"), 204];
  await start("daily.yml", KEY, [0, 0]);
  assert.equal(asked.length, 3);
});

test("it gives up when GitHub stays down, and at once when the key isn't good, without saying the key", async () => {
  answers = [503, 429, new DOMException(KEY, "TimeoutError")];
  await assert.rejects(start("daily.yml", KEY, [0, 0]), { message: "daily.yml was not started: TimeoutError" });
  assert.equal(asked.length, 3);
  for (const status of [401, 403, 404, 422]) {
    asked = [];
    answers = [status];
    await assert.rejects(start("daily.yml", KEY, [0, 0]), { message: `daily.yml was not started: GitHub answered ${status}` });
    assert.equal(asked.length, 1);
  }
});

test("a run that waits, such as one started by hand, is never pushed aside by the one on time", () => {
  const daily = readFileSync(new URL("../.github/workflows/daily.yml", import.meta.url), "utf8");
  assert.match(daily, /^concurrency:\n(?: {2}.*\n)* {2}queue: .*'max'/m);
});

test("a time that nobody planned is an error", async () => {
  await assert.rejects(starter.scheduled({ cron: "* * * * *" }, { GITHUB_KEY: KEY }), /No job/);
  assert.equal(asked.length, 0);
});
