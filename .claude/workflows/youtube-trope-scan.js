export const meta = {
  name: 'youtube-trope-scan',
  description: 'Scan Japanese and Korean YouTube for original drawn stories, read the winning videos\' scripts, and write a show card per trope with an episode plan',
  whenToUse: 'A trope scan, trend scan or demand-supply gap check on native JP/KR YouTube. Args: {repo, out, markets?, tropes?, judge_top?, pages?, expand?, min_age_days?, max_age_days?}. See .claude/skills/youtube-trope-scan/SKILL.md.',
  phases: [
    { title: 'Queries', detail: 'native search queries per trope, confirmed by autocomplete', model: 'opus' },
    { title: 'Scan', detail: 'search, filter, rank, cut judging batches', model: 'sonnet' },
    { title: 'Judge', detail: 'one agent per batch fills look, source and trope', model: 'sonnet' },
    { title: 'Existing-work check', detail: 'web search for a published work behind every copyable video', model: 'sonnet' },
    { title: 'Merge', detail: 'validate, write judgments.csv, re-render the report, fetch the copyable videos\' captions', model: 'sonnet' },
    { title: 'Script read', detail: 'read each cleared video\'s captions and replay peaks; un-clear what the script contradicts', model: 'sonnet' },
    { title: 'Gap read', detail: 'demand and supply per trope', model: 'opus' },
    { title: 'Show cards', detail: 'per trope cleared to adapt: the numbers, three renditions, an episode plan, the start command; the not-cleared tropes and why', model: 'opus' },
  ],
}

const a = args || {}
if (!a.repo || !a.out) throw new Error('args.repo and args.out are required absolute paths')
const repo = a.repo
const out = a.out
const markets = a.markets && a.markets.length ? a.markets : ['jp', 'kr']
const tropes = a.tropes || []
const judgeTop = a.judge_top || 50
const pages = a.pages || 1
const expand = a.expand === undefined ? 2 : a.expand
const minAge = a.min_age_days || 7
const maxAge = a.max_age_days || 28

// This machine runs two heavy agents at once at most, so fan-out goes through this instead of pipeline().
const MAX_AT_ONCE = 2
async function inPairs(items, run) {
  const results = []
  for (let i = 0; i < items.length; i += MAX_AT_ONCE) {
    results.push(...(await parallel(items.slice(i, i + MAX_AT_ONCE).map((item) => () => run(item)))))
  }
  return results
}

const skill = `${repo}/.claude/skills/youtube-trope-scan`
const rubric = `${skill}/RUBRIC.md`
const vocabulary = `${repo}/scripts/youtube_trope_vocabulary.json`
const judging = `${out}/judging`
const seedsFile = tropes.length ? `${out}/seeds.json` : `${repo}/scripts/youtube_native_traction_seeds_anime.json`
const scanCommand =
  `cd "${repo}" && uv run python scripts/youtube_native_traction.py --market ${markets.join(' ')} ` +
  `--seeds-file "${seedsFile}" --pages ${pages} --expand ${expand} --workers 5 ` +
  `--min-age-days ${minAge} --max-age-days ${maxAge} ` +
  `--exclude-tag official_or_trailer_hint --exclude-tag howto_or_music_hint --out "${out}"`
const judgingTool = `cd "${repo}" && uv run python scripts/youtube_trope_judging.py`
const teardownTool = `cd "${repo}" && uv run python scripts/youtube_trope_teardown.py`
const teardown = `${judging}/teardown`

const GOAL =
  'Goal of the whole run: find the story engines (tropes) that draw views on native Japanese and Korean YouTube ' +
  'from original drawn work, so the team can rebuild them in a world of its own. A trope is free to reuse; ' +
  'a specific existing work is not.'

if (tropes.length) {
  phase('Queries')
  const written = await agent(
    `${GOAL}\n\n` +
      `Write the native-language YouTube search queries for these tropes, for the markets ${markets.join(', ')} ` +
      `(jp = Japanese, kr = Korean):\n${JSON.stringify(tropes, null, 1)}\n\n` +
      `Rules:\n` +
      `- Write each query the way a native viewer types it into YouTube search: short, in native script, no translated English phrasing.\n` +
      `- 6 to 10 queries per trope per market. Mix the trope's own words with the drawn-format words natives use ` +
      `(jp: 漫画動画, 異世界漫画, 異世界アニメ, ボイスコミック, スカッと; kr: 썰툰, 영상툰, 모션 웹툰, 애니, 로판).\n` +
      `- Confirm every query against YouTube's own autocomplete before you keep it. For jp:\n` +
      `  curl -s -G "https://suggestqueries.google.com/complete/search" -H "User-Agent: Mozilla/5.0" --data-urlencode "client=firefox" --data-urlencode "ds=yt" --data-urlencode "hl=ja" --data-urlencode "gl=JP" --data-urlencode "q=<query>"\n` +
      `  (kr: hl=ko, gl=KR). The reply is JSON [query, [suggestions...]]. Keep a query only when it returns at least one suggestion. ` +
      `When it returns none, try a shorter or more common phrasing, or drop it.\n` +
      `- Write the kept queries to ${seedsFile} in exactly the shape of ${repo}/scripts/youtube_native_traction_seeds_anime.json ` +
      `(read that file first): {market: [{group, text}, ...]}, with group set to the trope's name from the list above.\n\n` +
      `Return the path and every kept query with its suggestion count.`,
    {
      label: 'write native queries',
      model: 'opus',
      effort: 'medium',
      schema: {
        type: 'object',
        properties: {
          seeds_file: { type: 'string' },
          queries: {
            type: 'array',
            items: {
              type: 'object',
              properties: {
                market: { type: 'string' },
                group: { type: 'string' },
                text: { type: 'string' },
                suggestions: { type: 'integer' },
              },
              required: ['market', 'group', 'text', 'suggestions'],
            },
          },
        },
        required: ['seeds_file', 'queries'],
      },
    },
  )
  if (!written || !written.queries.length) return { ok: false, stage: 'Queries', error: 'no query survived the autocomplete check' }
  log(`${written.queries.length} native queries kept for ${tropes.length} tropes`)
}

phase('Scan')
const scan = await agent(
  `${GOAL}\n\n` +
    `Run the scan, then cut the judging batches. Run both commands exactly as written; do not edit any file.\n\n` +
    `1. Scan (use the Bash tool with timeout 600000):\n   ${scanCommand}\n` +
    `   It prints one JSON funnel line per market, then "fetched this run: ...", then the output paths. ` +
    `Every page and video it fetches is cached under ${out}/raw, so if the command hits the timeout, run the same command again ` +
    `(up to 4 times in total) and it continues from where it stopped. ` +
    `If it exits with code 2, YouTube refused or bot-checked it: stop, do not retry, and return ok=false with the exact message.\n` +
    `2. Batches:\n   cd "${repo}" && uv run --with pillow python scripts/youtube_trope_judging.py batches --out "${out}" --top ${judgeTop}\n` +
    `   It prints JSON with the batches it wrote.\n\n` +
    `Return the kept count per market from the funnel lines, and the batches, to_judge and not_judged values from the second command's JSON, unchanged.`,
  {
    label: 'scan and batch',
    model: 'sonnet',
    effort: 'low',
    schema: {
      type: 'object',
      properties: {
        ok: { type: 'boolean' },
        error: { type: 'string' },
        kept: {
          type: 'array',
          items: {
            type: 'object',
            properties: { market: { type: 'string' }, kept: { type: 'integer' } },
            required: ['market', 'kept'],
          },
        },
        batches: {
          type: 'array',
          items: {
            type: 'object',
            properties: { batch: { type: 'string' }, market: { type: 'string' }, videos: { type: 'integer' } },
            required: ['batch', 'market', 'videos'],
          },
        },
        to_judge: { type: 'integer' },
        not_judged: { type: 'integer' },
      },
      required: ['ok', 'kept', 'batches', 'to_judge', 'not_judged'],
    },
  },
)
if (!scan || !scan.ok) return { ok: false, stage: 'Scan', error: scan ? scan.error : 'the scan agent did not finish' }
if (!scan.batches.length) return { ok: false, stage: 'Scan', error: 'the scan kept no videos, so there is nothing to judge', kept: scan.kept }
log(
  `kept ${scan.kept.map((k) => `${k.market} ${k.kept}`).join(', ')}; judging the top ${scan.to_judge}, ` +
    `leaving ${scan.not_judged} kept videos unjudged`,
)

const JUDGED_SCHEMA = {
  type: 'object',
  properties: {
    batch: { type: 'string' },
    valid: { type: 'boolean' },
    judged: { type: 'integer' },
    copyable_yes: { type: 'integer' },
    proposed_tropes: { type: 'array', items: { type: 'string' } },
    error: { type: 'string' },
  },
  required: ['batch', 'valid', 'judged', 'copyable_yes', 'proposed_tropes'],
}

const judged = (
  await inPairs(scan.batches, (b) =>
    agent(
      `${GOAL}\n\n` +
        `Judge batch ${b.batch} (${b.videos} videos, market ${b.market}).\n\n` +
        `Read, in this order:\n` +
        `- ${rubric} : the rubric. Follow it exactly; its enum values are checked by a script.\n` +
        `- ${vocabulary} : the trope vocabulary, name plus description.\n` +
        `- ${judging}/batch_${b.batch}.json : the videos, each with the number n printed on its thumbnail.\n` +
        `- ${judging}/batch_${b.batch}.jpg : the thumbnail sheet. Open it with the Read tool and look at every numbered thumbnail.\n\n` +
        `For each video, decide the look from its thumbnail, decide based_on from the thumbnail, title, channel name, length and tags together, ` +
        `then check the story against each vocabulary entry in turn before you name a trope.\n\n` +
        `Write ${judging}/batch_${b.batch}.judged.json as {"judgments": [...]}, one object per video, in the batch's order.\n` +
        `Then run:\n   ${judgingTool} validate --out "${out}" --batch ${b.batch}\n` +
        `It lists every problem. Fix the file and run it again until it prints "valid": true. ` +
        `Do not weaken a judgment to make it pass: when the check says a copyable video lacks a drawn look or an original source, the judgment was wrong, so correct the field that is wrong.\n\n` +
        `Return the counts from your final file. valid must be the validator's own last answer.`,
      { label: `judge ${b.batch}`, phase: 'Judge', model: 'sonnet', effort: 'medium', schema: JUDGED_SCHEMA },
    ),
  )
).filter(Boolean)
const invalid = scan.batches.filter((b) => !judged.some((j) => j.batch === b.batch && j.valid))
if (invalid.length) {
  return { ok: false, stage: 'Judge', error: `no valid judgment for batch ${invalid.map((b) => b.batch).join(', ')}`, out }
}
const candidates = judged.reduce((n, j) => n + j.copyable_yes, 0)
log(`judged ${judged.reduce((n, j) => n + j.judged, 0)} videos; ${candidates} look copyable before the existing-work check`)

phase('Existing-work check')
const checkedMarkets = [...new Set(scan.batches.map((b) => b.market))]
const checks = (
  await inPairs(checkedMarkets, (market) =>
    agent(
      `${GOAL}\n\n` +
        `You are the skeptic. A judge marked some ${market} videos as original stories we may copy the trope from. ` +
        `Copying from a video that is really an existing published work is the costly mistake, so try to prove each one is an existing work.\n\n` +
        `1. List the candidates:\n   ${judgingTool} candidates --out "${out}" --market ${market}\n` +
        `   Each candidate carries the video's own description and tags. If the list is empty, write {"checks": []} to the file in step 4 and return zeros.\n` +
        `2. Read the section "The existing-work check" in ${rubric}. For each candidate, read its description and tags before you search, and set description_says:\n` +
        `   "names_source" when they name where the story comes from: a published work, a broadcast or radio show, another creator, or that the video is a retelling. ` +
        `Then existing_work is "yes" and the evidence quotes the description. If it only says that some of the channel's videos are retellings, existing_work is "unclear" ` +
        `with unclear_why "close_work" and the source in work. Never "no".\n` +
        `   "own_work" when they say the channel made the story itself (its own series, credits for its own planning, story or drawing) and name no source. ` +
        `This is evidence, not proof: a channel can call a retelling its own, so still search. A published work with the same title or distinctive premise means "yes". ` +
        `If the searches ran and found no such work, it is "no".\n` +
        `   "silent" when they say nothing about where the story comes from, or are empty. Then step 3 decides.\n` +
        `   A viewer's anecdote the channel turned into its own cartoon is the channel's own work. A named broadcast or radio show's listener stories are a source.\n` +
        `   For "names_source" and "own_work", copy the words that say it into description_quote, exactly as written in the description, or one whole tag. ` +
        `The script refuses a quote it cannot find there.\n` +
        `3. Unless the description names a source, search the web in the video's own language ` +
        `(load a web search tool with ToolSearch if you do not have one). Run at least two searches per video: the title's distinctive phrase on its own, ` +
        `and that phrase or the premise with a format word such as ` +
        `漫画, 小説, なろう, カクヨム, コミカライズ (jp) or 웹툰, 웹소설, 카카오페이지, 네이버 시리즈, 원작 (kr). ` +
        `A published manga, light novel, web novel, webtoon or anime with the same title or the same distinctive premise means existing_work "yes". ` +
        `A generic premise shared by many stories is not a match. Other videos by the same channel are not a published work.\n` +
        `   What a search result means: an original story has no footprint on the web, so few results, or only unrelated works, is what an original looks like. ` +
        `That is "no", not "unclear". existing_work is "no" when the searches ran and none of the results is a published work with the same title or the same distinctive premise, ` +
        `for a silent description and for "own_work" alike.\n` +
        `   Every "unclear" says why, in unclear_why: "close_work" when a specific published work has a close premise but is not clearly the same story ` +
        `(name it in work); "no_search" when the search tool did not run or returned an error; "nothing_found" only when the description is silent ` +
        `and the title states no premise to search for (a single common word or stock phrase, such as a video titled just 동거, "Cohabitation"), so no search can tell either way. ` +
        `With "own_work", such a title is still "no".\n` +
        `4. Write ${judging}/ip_check_${market}.json as {"checks": [{"video_id", "description_says", "description_quote", "searched", "existing_work", "evidence", "unclear_why", "work"}]}, ` +
        `one entry per candidate (description_quote, unclear_why and work only where they apply). ` +
        `searched is the list of query strings you actually ran for that video, at least two different ones; leave it out only when the description names a source or the search could not run. ` +
        `evidence is one sentence naming what the results showed for THIS video, never a sentence reused across videos, ` +
        `with the work's name, and its URL when a search found it, when existing_work is "yes".\n\n` +
        `Return the counts.`,
      {
        label: `existing-work check ${market}`,
        phase: 'Existing-work check',
        model: 'sonnet',
        effort: 'medium',
        schema: {
          type: 'object',
          properties: {
            market: { type: 'string' },
            checked: { type: 'integer' },
            existing_yes: { type: 'integer' },
            existing_no: { type: 'integer' },
            existing_unclear: { type: 'integer' },
          },
          required: ['market', 'checked', 'existing_yes', 'existing_no', 'existing_unclear'],
        },
      },
    ),
  )
).filter(Boolean)
log(checks.map((c) => `${c.market}: ${c.existing_no} cleared, ${c.existing_yes} existing works, ${c.existing_unclear} not cleared`).join('; '))

phase('Merge')
const MERGE_SCHEMA = {
  type: 'object',
  properties: {
    ok: { type: 'boolean' },
    error: { type: 'string' },
    judged: { type: 'integer' },
    copyable_yes: { type: 'integer' },
    copyable_no: { type: 'integer' },
    copyable_unclear: { type: 'integer' },
    proposed_tropes: { type: 'array', items: { type: 'string' } },
    description_read: {
      type: 'object',
      properties: { names_source: { type: 'integer' }, own_work: { type: 'integer' }, silent: { type: 'integer' } },
    },
    unjudged_kept_videos: { type: 'integer' },
    refetched_anything: { type: 'boolean' },
    read_batches: {
      type: 'array',
      items: {
        type: 'object',
        properties: { batch: { type: 'string' }, videos: { type: 'array', items: { type: 'string' } } },
        required: ['batch', 'videos'],
      },
    },
    no_captions: { type: 'array', items: { type: 'string' } },
  },
  required: ['ok', 'judged', 'copyable_yes', 'copyable_no', 'copyable_unclear', 'proposed_tropes', 'unjudged_kept_videos', 'read_batches'],
}
const mergePrompt =
  `${GOAL}\n\n` +
  `Merge the judgments, re-render the report and fetch the copyable videos' captions. Run the commands exactly as written; do not edit any file.\n\n` +
  `1. ${judgingTool} merge --out "${out}"\n` +
  `   On success it prints a JSON summary. If it exits non-zero it names a file and lists what is wrong with it: ` +
  `return ok=false with that whole message as error, and zeros for the counts.\n` +
  `2. Only after step 1 succeeds, re-render the report from the cache:\n   ${scanCommand}\n` +
  `   Its "fetched this run" line should read search=0 suggest=0 enrich=0. Set refetched_anything to whether any of the three is above zero.\n` +
  `3. Only after step 2 succeeds (use the Bash tool with timeout 600000):\n   ${teardownTool} fetch --out "${out}"\n` +
  `   It fetches captions and replay data for the copyable videos and prints JSON. Return its "batches" list as read_batches and its "no_captions" list, both unchanged. ` +
  `If it exits non-zero, return ok=false with its message as error.\n\n` +
  `Return the step 1 summary's numbers unchanged.`
let merged = await agent(mergePrompt, { label: 'merge and render', model: 'sonnet', effort: 'low', schema: MERGE_SCHEMA })
if (merged && !merged.ok) {
  log(`merge refused: ${merged.error}`)
  await agent(
    `${GOAL}\n\n` +
      `The merge of this run's judgments was refused with this message:\n\n${merged.error}\n\n` +
      `Repair the file it names, and only that file, under ${judging}. Read ${rubric} first. ` +
      `A judged file (batch_*.judged.json) is repaired by redoing the judgments it reports as missing or invalid, from the batch's .json list and .jpg sheet, ` +
      `then running: ${judgingTool} validate --out "${out}" --batch <id> until it prints "valid": true. ` +
      `An existing-work file (ip_check_*.json) is repaired by doing the missing checks as that rubric section describes ` +
      `(candidates come from: ${judgingTool} candidates --out "${out}" --market <market>, each with its description and tags), and removing entries for videos that are not candidates. ` +
      `Every entry carries description_says, and description_quote copied from that video's description or tags unless description_says is "silent". ` +
      `Every entry also carries searched, the at least two different queries actually run for that video, unless the description names a source or unclear_why is "no_search". ` +
      `"nothing_found" is only for a silent description whose title states no premise to search for. ` +
      `Never mark a video's existing_work "no" without having searched for it, and never when its description names a source.`,
    { label: 'repair refused file', phase: 'Merge', model: 'sonnet', effort: 'medium' },
  )
  merged = await agent(mergePrompt, { label: 'merge and render (after repair)', phase: 'Merge', model: 'sonnet', effort: 'low', schema: MERGE_SCHEMA })
}
if (!merged || !merged.ok) return { ok: false, stage: 'Merge', error: merged ? merged.error : 'the merge agent did not finish', out }
log(`${merged.copyable_yes} cleared to adapt, ${merged.copyable_unclear} not cleared, ${merged.unjudged_kept_videos} kept videos unjudged`)
const described = merged.description_read || {}
log(`descriptions read: ${described.names_source ?? 0} name a source, ${described.own_work ?? 0} say the channel made it, ${described.silent ?? 0} silent`)

phase('Script read')
const readBatches = merged.read_batches || []
const scriptReads = (
  await inPairs(readBatches, (b) =>
    agent(
      `${GOAL}\n\n` +
        `The judges worked from titles and thumbnails. You read what the videos actually say. ` +
        `Read the scripts of these ${b.videos.length} videos: ${b.videos.join(', ')}.\n\n` +
        `First read the section "Script read" in ${rubric}. Then, for each video id:\n` +
        `1. Read ${teardown}/<id>.json : an excerpt of the video's own captions with times (lines), the stretches it covers (windows), ` +
        `its most replayed stretches (peaks) and its chapters. Auto captions drop punctuation and mis-hear names; read through that.\n` +
        `2. Write ${teardown}/<id>.read.json with exactly the fields that section names.\n` +
        `3. Run:\n   ${teardownTool} validate --out "${out}" --video <id>\n` +
        `   It lists every problem. Fix the file and run it again until it prints "valid": true. ` +
        `Every native line you quote is checked against the transcript, so copy it from lines; do not retype it from memory or tidy it. ` +
        `When the excerpt does not show the unfair moment or the turn, write null. Do not guess a time to make the file pass.\n\n` +
        `Return how many reads the validator accepted.`,
      {
        label: `read scripts ${b.batch}`,
        phase: 'Script read',
        model: 'sonnet',
        effort: 'medium',
        schema: {
          type: 'object',
          properties: { batch: { type: 'string' }, videos: { type: 'integer' }, valid: { type: 'integer' } },
          required: ['batch', 'videos', 'valid'],
        },
      },
    ),
  )
).filter(Boolean)
const applied = await agent(
  `${GOAL}\n\n` +
    `Apply the script reads, re-render the report and gather each copyable trope's numbers. Run the commands exactly as written; do not edit any file.\n\n` +
    `1. ${teardownTool} collect --out "${out}"\n` +
    `   It prints JSON: script_reads, and left_out (video id to the reasons a read was left out).\n` +
    `2. ${judgingTool} merge --out "${out}"\n` +
    `   It prints a JSON summary that now includes held_by_script_read. If it exits non-zero, return ok=false with its whole message as error.\n` +
    `3. Only after step 2 succeeds, re-render the report from the cache:\n   ${scanCommand}\n` +
    `4. Only after step 3 succeeds:\n   ${judgingTool} cards --out "${out}"\n` +
    `   It writes ${judging}/cards.json from the re-rendered videos.csv. If it exits non-zero, return ok=false with its message as error.\n\n` +
    `Return script_reads and the number of left_out entries from step 1, and held_by_script_read and the copyable counts from step 2, unchanged.`,
  {
    label: 'apply script reads',
    phase: 'Script read',
    model: 'sonnet',
    effort: 'low',
    schema: {
      type: 'object',
      properties: {
        ok: { type: 'boolean' },
        error: { type: 'string' },
        script_reads: { type: 'integer' },
        left_out: { type: 'integer' },
        held_by_script_read: { type: 'array', items: { type: 'string' } },
        copyable_yes: { type: 'integer' },
        copyable_no: { type: 'integer' },
        copyable_unclear: { type: 'integer' },
      },
      required: ['ok', 'script_reads', 'left_out', 'held_by_script_read', 'copyable_yes', 'copyable_no', 'copyable_unclear'],
    },
  },
)
if (!applied || !applied.ok) return { ok: false, stage: 'Script read', error: applied ? applied.error : 'the script reads were not applied', out }
log(
  `${applied.script_reads} scripts read by ${scriptReads.length} agents, ${applied.left_out} left out, ` +
    `${applied.held_by_script_read.length} videos not cleared by their own script; ${applied.copyable_yes} cleared now`,
)

const gapPrompt =
  `${GOAL}\n\n` +
    `Write the gap read for the person choosing the next show. They have not seen this run.\n\n` +
    `Read:\n` +
    `- ${judging}/cards.json : one entry per market and copyable trope, with its videos, channels, median views per month, lengths, subscribers and top videos. ` +
    `Use these numbers unchanged for every per-trope figure; do not recompute them.\n` +
    `- ${out}/report.md : the funnel and the query-group tables per market.\n` +
    `- ${out}/videos.csv : every kept video. The copyable ones have copyable = yes; trope, look, based_on, title_meaning and judgment_note are filled for judged rows only. ` +
    `copyable = unclear rows carry not_cleared_because: one or more reasons, separated by ";", each a code with the work named after "=".\n` +
    `- ${judging}/cards.json "not_cleared_tropes" : tropes with no cleared video, with each video's reasons and the count per reason.\n` +
    `- ${judging}/proposed_tropes.json : tropes a judge proposed that are not in the vocabulary.\n` +
    `- ${vocabulary} : what each trope name means.\n\n` +
    `Compute every other number with a short Python script over videos.csv; do not estimate from reading. ` +
    `Use the views_per_month column as it stands. It is views / age in days x 30 from one snapshot, so it is a rate, not a total. ` +
    `Claim nothing about a file you have not quoted from.\n\n` +
    `Write ${out}/gap_read.md with these parts, in this order:\n` +
    `1. The answer in three sentences or fewer: which tropes show the strongest demand from original drawn work in each market.\n` +
    `2. One table per market, one row per copyable trope, sorted by median views per month: videos, distinct channels, median views per month, ` +
    `median length in minutes, median channel subscribers, and the top video as a link with its English title meaning.\n` +
    `3. Demand against supply, per market: where few channels serve a trope that still earns high views per month, say so and name the numbers. ` +
    `Where many channels crowd a trope, say that.\n` +
    `4. What the winning videos share: words that recur in their titles, their lengths, what their thumbnails show (from title_meaning and judgment_note only). ` +
    `Then, from the "script" entry cards.json carries for a model video whose captions were read: how those videos open (hook_type and the opening line's meaning), ` +
    `by which second the premise is clear, when the unfair moment and the turn come, and what happens at the most replayed moments. Say how many videos each statement rests on.\n` +
    `5. What was dropped or not cleared, and why it matters: how many of the judged videos were re-uploads, recaps, fan works, photoreal originals or existing works caught by the check, per market. ` +
    `Then the not-cleared videos per trope, with the count per reason, starting with the tropes that have no cleared video at all.\n` +
    `6. Proposed tropes, each with its one-sentence description and its videos, for a person to accept into the vocabulary or reject.\n` +
    `7. Limits: ${merged.unjudged_kept_videos} kept videos were not judged; judgments come from thumbnails and titles; ` +
    `a script read covers a copyable video's first ten minutes, its replay peaks and its ending, from captions that can mis-hear; ` +
    `the region setting is partial; and any trope with fewer than three videos is an example, not a measurement. Mark those rows in the tables.\n\n` +
    `Words. Call a copyable = yes video "cleared to adapt" and a copyable = unclear video "not cleared"; never write "copyable", "unclear" or "held back". ` +
    `A not-cleared video's views are "left out of the demand numbers". Whenever you mention not-cleared videos, say why, from not_cleared_because: ` +
    `the count per reason in plain words ("2 have a close published work, a Kadokawa light novel; 4: the title is too generic to search and the description says nothing"), never one blanket reason. ` +
    `A trope with no cleared video goes under part 5 with its videos, channels, median views per month and its reasons.\n\n` +
    `Write plain declarative sentences. No sales language, no advice the numbers do not support, no recommendation to copy any specific video. ` +
    `Every claim carries its count.\n\n` +
    `Return the path, a two-sentence headline, and the top tropes per market.`
const GAP_SCHEMA = {
  type: 'object',
  properties: {
    path: { type: 'string' },
    headline: { type: 'string' },
    top_tropes: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          market: { type: 'string' },
          trope: { type: 'string' },
          videos: { type: 'integer' },
          channels: { type: 'integer' },
          median_views_per_month: { type: 'number' },
        },
        required: ['market', 'trope', 'videos', 'channels', 'median_views_per_month'],
      },
    },
  },
  required: ['path', 'headline', 'top_tropes'],
}

const cardsPrompt =
  `${GOAL}\n\n` +
  `Write the show cards: for each trope this run found an original drawn video for, what the team needs to start a show of its own on that trope.\n\n` +
  `1. Read the section "Show cards" in ${rubric}, then ${judging}/cards.json, which holds each card's numbers. Do not edit that file. ` +
  `Each card carries its trope, the trope's description, and its model videos with native titles, title meanings and notes. ` +
  `A model video whose captions were read also carries "script": its opening line, hook type, timings, beats and most replayed lines. ` +
  `Write the hook and the episode_plan from those scripts, not from the titles.\n` +
  `2. Write ${judging}/renditions.json as {"cards": [...]}, one object per card, with exactly the fields that section names.\n` +
  `3. Run:\n   ${judgingTool} render-cards --out "${out}"\n` +
  `   It lists every problem. Fix renditions.json and run it again until it prints "valid": true. It writes ${out}/show_cards.md.\n\n` +
  `Return the path of show_cards.md and the counts. valid must be the command's own last answer.`
const CARDS_SCHEMA = {
  type: 'object',
  properties: {
    path: { type: 'string' },
    valid: { type: 'boolean' },
    cards: { type: 'integer' },
    measured: { type: 'integer' },
  },
  required: ['path', 'valid', 'cards', 'measured'],
}

merged.copyable_yes = applied.copyable_yes
merged.copyable_no = applied.copyable_no
merged.copyable_unclear = applied.copyable_unclear

phase('Gap read')
const [gap, cards] = await parallel([
  () => agent(gapPrompt, { label: 'write gap read', phase: 'Gap read', model: 'opus', effort: 'medium', schema: GAP_SCHEMA }),
  () =>
    merged.copyable_yes
      ? agent(cardsPrompt, { label: 'write show cards', phase: 'Show cards', model: 'opus', effort: 'medium', schema: CARDS_SCHEMA })
      : null,
])
if (cards) log(`${cards.cards} show cards, ${cards.measured} of them measured`)

return {
  ok: true,
  out,
  kept: scan.kept,
  judged: merged.judged,
  not_judged: merged.unjudged_kept_videos,
  copyable: { yes: merged.copyable_yes, no: merged.copyable_no, unclear: merged.copyable_unclear },
  existing_work_checks: checks,
  description_read: merged.description_read || {},
  script_reads: { read: applied.script_reads, left_out: applied.left_out, no_captions: merged.no_captions || [], held_back: applied.held_by_script_read },
  proposed_tropes: merged.proposed_tropes,
  gap_read: gap ? gap.path : null,
  show_cards: cards && cards.valid ? cards.path : null,
  headline: gap ? gap.headline : null,
  top_tropes: gap ? gap.top_tropes : [],
}
