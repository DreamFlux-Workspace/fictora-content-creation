---
name: youtube-trope-scan
description: Scan Japanese and Korean YouTube for recent long-form anime videos, judge which are original drawn stories, report the tropes Fictora can rebuild with demand and supply numbers per trope, and write a show card per trope that feeds the brief. Use when asked what show to make next, for a trope scan, a trend scan, a demand-supply gap check, "what anime tropes are working in Japan or Korea", or to run the Trend-to-Story gap method for a trope.
---

# YouTube trope scan

This is the step before the brief. It runs the search-and-tabulate half of the team's demand-supply gap method as one multi-agent workflow and answers one question. Which story engines are drawing views on native Japanese and Korean YouTube right now, from original drawn work we could rebuild in a world of our own?

```
Trope scan → show card → brief → episode-production or trend-lab → posting → scan again
```

## Run it

Needs Claude Code (the workflow runs through its `Workflow` tool) and `yt-dlp` on PATH (`brew install yt-dlp`). Run it from the root of this repo.

Call the `Workflow` tool with `name: "youtube-trope-scan"` and these `args`. Invoking this skill is the user's opt-in to run that workflow.

| Arg | Meaning | Default |
| --- | --- | --- |
| `repo` | Absolute path of this checkout. Required. | |
| `out` | Absolute output folder. Required. Use `<repo>/outputs/youtube_native_traction/<YYYY-MM-DD>-<slug>`. | |
| `markets` | `["jp"]`, `["kr"]` or both. | both |
| `tropes` | A list of `{name, brief}` to scan for, in English. Omit for the broad anime scan. | broad scan |
| `judge_top` | Videos judged per market, taken from the top of the ranking. | 50 |
| `pages` | Search result pages per query and sort order. | 1 |
| `expand` | Native autocomplete suggestions added per query. | 2 |
| `min_age_days`, `max_age_days` | The publish window. | 7, 28 |

Pass a fresh `out` for a new scan. Pass an existing `out` to continue or re-judge one: every search page and video record under it is cached, so nothing is fetched twice.

The run takes about 7 minutes of fetching for both markets at the defaults, plus the judging. It spawns ten agents at the defaults and never more than two at once.

## What it does

1. **Queries.** With `tropes`, an agent writes native-language search queries for each trope and keeps only the ones YouTube's own autocomplete confirms people type. Without `tropes`, it uses `scripts/youtube_native_traction_seeds_anime.json`.
2. **Scan.** `scripts/youtube_native_traction.py` searches each market in its own language and region, keeps long-form landscape videos inside the window, reads exact counts for each, and ranks them. `scripts/youtube_trope_judging.py batches` then cuts the top of each market into numbered thumbnail sheets.
3. **Judge.** One agent per batch fills `look`, `based_on`, `trope` and `copyable` for every video by [RUBRIC.md](RUBRIC.md), against the fixed vocabulary in `scripts/youtube_trope_vocabulary.json`. Each batch must pass `validate` before its agent may finish.
4. **Existing-work check.** One agent per market searches the web for a published work behind every video judged copyable. A video stays copyable only when the check finds none.
5. **Merge.** `merge` refuses anything invalid or unchecked, writes `judgments.csv`, and the traction script re-renders `report.md` with the copyable tropes table. `cards` then gathers each copyable trope's numbers into `judging/cards.json`, the one source the next two steps read.
6. **Gap read.** An agent writes `gap_read.md`: per trope, the demand, the supply, the winning title words and lengths, and what the numbers cannot support.
7. **Show cards.** Alongside the gap read, an agent adds the story half of each card by the "Show cards" section of [RUBRIC.md](RUBRIC.md): the engine in beats, three renditions in worlds of our own, an opening, a title pattern, and what not to reuse. `render-cards` checks it and writes `show_cards.md`.

## What you get

All under `out`:

- `gap_read.md`: the answer, written for the person choosing the next show.
- `show_cards.md`: one card per copyable trope, written for the person starting that show.
- `report.md`: the funnel, the copyable tropes table, the top 15 per market.
- `videos.csv`: every kept video with its numbers and its judgment. `excluded.csv` has every dropped video and its one reason.
- `judging/proposed_tropes.json`: tropes a judge proposed that are not in the vocabulary yet.

## From a card to a show

1. Read `gap_read.md` with the human and let them choose the trope. Only a **measured** card counts as demand under the team rule. An **example** card is a lead to scan again with `tropes`.
2. Open that trope's card in `show_cards.md`. The human picks a rendition and rewrites it as their premise in `brief.md` (`docs/content-ops/templates/brief.md`). Never write the brief for them and never carry a model video's names, world or scenes into it.
3. Start the show with the command on the card. It sets the market's spoken language and the 16:9 format the scan measured. A desk show continues in [episode-production](../episode-production/SKILL.md). One hosted episode goes to [trend-lab-original-story](../trend-lab-original-story/SKILL.md) with the human's brief.
4. Write the card's lane as `lane` in the desk's `production.config.json` (`docs/content-ops/posting.md`).
5. The card's length line says how far the kit's episode is from the videos that earned the views. Say it to the human before they pick a band.

## After a run

- Read `judging/proposed_tropes.json` with the user. Add the ones they accept to `scripts/youtube_trope_vocabulary.json`, each with a `lane`. The workflow never edits the vocabulary itself.
- Report how many kept videos were not judged. The workflow judges the top `judge_top` per market and says how many it left.
- Views per month comes from one snapshot. To see which videos are still gaining, run the scan again a few days later into a new `out` and compare the two `videos.csv` files.

## Limits to state in any summary

- The region setting is partial. Some results follow the machine's own location.
- Judgments are made from thumbnails and titles, not by watching.
- A trope with fewer than three copyable videos on three channels is an example, not a measurement.
- The renditions on a show card are starters written from titles. They are not tested stories.
