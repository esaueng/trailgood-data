// Starts the two jobs of this project on GitHub on time. GitHub has a schedule of its own, but starts it hours late when it is
// busy, or not at all.
//
// It holds one secret, GITHUB_KEY: a key for this project alone, with the permission "Actions: write". Whoever has it can start
// the jobs, also with their options, stop them and delete their records, but can't change what the jobs do, write to the
// repository or its releases, or read the key that the app trusts. Nothing here answers requests.

const TO = "https://api.github.com/repos/esaueng/trailgood-data/actions/workflows";

// By the times in starter.jsonc, in UTC.
export const JOBS = {
  // Closures and trails: early morning and early afternoon in Michigan.
  "20 9,17 * * *": "daily.yml",
  // Once an hour. The second one ends after a few seconds, unless the first one failed.
  "7,37 * * * *": "weather.yml",
};
// Between one try and the next. The second is longer than the minute that GitHub asks for when it is asked too much. When it is
// down for longer, the next time is soon enough.
const PAUSES = [15e3, 120e3];

/** Asks GitHub to run a job on the main branch. Says what went wrong without ever saying the key. */
export async function start(job, key, pauses = PAUSES) {
  for (let tries = 0; ; tries += 1) {
    let problem;
    let isOver = false;
    try {
      const answer = await fetch(`${TO}/${job}/dispatches`, {
        method: "POST",
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${key}`,
          "Content-Type": "application/json",
          "User-Agent": "trailgood-starter",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        body: JSON.stringify({ ref: "main" }),
        // The key goes to this address and nowhere else.
        redirect: "manual",
        signal: AbortSignal.timeout(20e3),
      });
      if (answer.ok) return;
      problem = `GitHub answered ${answer.status}`;
      // A key that has run out doesn't get better by asking again.
      isOver = answer.status < 500 && answer.status !== 429;
    } catch (error) {
      // It may have been started all the same. Then the second one waits for the first, and finds little to do.
      problem = error.name;
    }
    if (isOver || tries === pauses.length) throw new Error(`${job} was not started: ${problem}`);
    await new Promise((resolve) => setTimeout(resolve, pauses[tries]));
  }
}

export default {
  async scheduled(controller, env) {
    const job = JOBS[controller.cron];
    if (!job) throw new Error(`No job for ${controller.cron}`);
    await start(job, env.GITHUB_KEY);
    console.log(`${job} started`);
  },
};
