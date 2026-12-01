---
name: youtube-trope-scan
description: Scan Japanese and Korean YouTube for recent long-form anime videos, judge which are original drawn stories, read the winning videos' own scripts, report the tropes Fictora can rebuild with demand and supply numbers per trope, and write a show card per trope with an episode plan that feeds the brief. Use when asked what show to make next, for a trope scan, a trend scan, a demand-supply gap check, "what anime tropes are working in Japan or Korea", or to run the Trend-to-Story gap method for a trope.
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

The run takes about 7 minutes of fetching for both markets at the defaults, plus the judging and the script reads. It spawns about 16 agents at the defaults and never more than two at once.

## What it does

1. **Queries.** With `tropes`, an agent writes native-language search queries for each trope and keeps only the ones YouTube's own autocomplete confirms people type. Without `tropes`, it uses `scripts/youtube_native_traction_seeds_anime.json`.
2. **Scan.** `scripts/youtube_native_traction.py` searches each market in its own language and region, keeps long-form landscape videos inside the window, reads exact counts for each, and ranks them. `scripts/youtube_trope_judging.py batches` then cuts the top of each market into numbered thumbnail sheets.
3. **Judge.** One agent per batch fills `look`, `based_on`, `trope` and `copyable` for every video by [RUBRIC.md](RUBRIC.md), against the fixed vocabulary in `scripts/youtube_trope_vocabulary.json`. Each batch must pass `validate` before its agent may finish.
4. **Existing-work check.** One agent per market reads each copyable video's own description and tags, then searches the web for a published work behind it. A description that names a source means the video is never cleared. Each check runs at least two searches per video and records them. Few results, or only unrelated works, is what an original looks like, so it clears the video. A video is cleared to adapt only when the check finds no published work. Otherwise it is not cleared, and the check says why: a close published work (named), a title too generic to search with a description that says nothing, or a search that could not run.
5. **Merge.** `merge` refuses anything invalid or unchecked, writes `judgments.csv`, and the traction script re-renders `report.md` with the copyable tropes table.
6. **Script read.** `scripts/youtube_trope_teardown.py fetch` pulls each copyable video's own captions, its most replayed stretches and its chapters. One agent per five videos reads them by the "Script read" section of [RUBRIC.md](RUBRIC.md): the opening line, the hook type, when the premise is clear, when the unfair moment and the turn come, and the line at each replay peak. Every quoted line is checked against the transcript. A second `merge` marks not cleared a video whose own script names a published work or does not show the trope, and keeps that reason beside any other. `cards` then gathers each copyable trope's numbers and script reads into `judging/cards.json`, the one source the next two steps read.
7. **Gap read.** An agent writes `gap_read.md`: per trope, the demand, the supply, the winning title words and lengths, and what the numbers cannot support.
8. **Show cards.** Alongside the gap read, an agent adds the story half of each card by the "Show cards" section of [RUBRIC.md](RUBRIC.md): the engine in beats, three renditions in worlds of our own, an opening, a title pattern, what not to reuse, and an episode plan of four 15-second takes drawn from the script reads. `render-cards` checks it and writes `show_cards.md`.

## What you get

All under `out`:

- `gap_read.md`: the answer, written for the person choosing the next show.
- `show_cards.md`: one card per trope with a video cleared to adapt, written for the person starting that show. A card whose videos were read shows what they do on screen and an episode plan. Each card lists its not-cleared videos with their reasons, and a last table lists the tropes with no cleared video and why.
- `judging/teardown.json`: every script read, with its quoted lines and times.
- `report.md`: the funnel, the copyable tropes table, the top 15 per market.
- `videos.csv`: every kept video with its numbers and its judgment. `excluded.csv` has every dropped video and its one reason.
- `judging/proposed_tropes.json`: tropes a judge proposed that are not in the vocabulary yet.

## From a card to a show

1. Read `gap_read.md` with the human and let them choose the trope. Only a **measured** card counts as demand under the team rule. An **example** card is a lead to scan again with `tropes`.
2. Open that trope's card in `show_cards.md`. The human picks a rendition and rewrites it as their premise in `brief.md` (`docs/content-ops/templates/brief.md`). Never write the brief for them and never carry a model video's names, world, scenes or quoted lines into it.
3. Read the card's "What the model videos do" table and its episode plan with the human before they write the hook and the lines. The plan says what each take must do and which model-video timing it rests on.
4. Start the show with the command on the card. It sets the market's spoken language and the 16:9 format the scan measured. A desk show continues in [episode-production](../episode-production/SKILL.md). One hosted episode goes to [trend-lab-original-story](../trend-lab-original-story/SKILL.md) with the human's brief.
5. Write the card's lane as `lane` in the desk's `production.config.json` (`docs/content-ops/posting.md`).
6. The card's length line says how far the kit's episode is from the videos that earned the views. Say it to the human before they pick a band.

## After a run

- Read `judging/proposed_tropes.json` with the user. Add the ones they accept to `scripts/youtube_trope_vocabulary.json`, each with a `lane`. The workflow never edits the vocabulary itself.
- Report how many kept videos were not judged. The workflow judges the top `judge_top` per market and says how many it left.
- Views per month comes from one snapshot. To see which videos are still gaining, run the scan again a few days later into a new `out` and compare the two `videos.csv` files.

## Limits to state in any summary

- The region setting is partial. Some results follow the machine's own location.
- Judgments are made from thumbnails and titles. Only the copyable videos are read, from captions: the first ten minutes, the replay peaks and the ending. Auto captions mis-hear.
- The model videos run for minutes or hours. Their timings guide the opening and the order of beats of a 60-second episode, not its pacing.
- A trope with fewer than three copyable videos on three channels is an example, not a measurement.
- The renditions and the episode plan on a show card are starters. They are not tested stories.
